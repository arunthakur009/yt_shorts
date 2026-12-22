"""Optional local CPU Kokoro ONNX TTS provider."""

from __future__ import annotations

import os
import urllib.request
from pathlib import Path
from typing import Any

from studio.audio.base import TTSProviderError
from studio.audio.cache import NarrationCache, compute_segment_cache_key
from studio.audio.models import (
    NarrationScript,
    SegmentSynthesisResult,
    TTSCapabilities,
    TTSProviderType,
    VoiceInfo,
)
from studio.audio.providers.base import TTSSegmentRequest, apply_pronunciations
from studio.publishing.approvals import compute_sha256

KOKORO_RELEASE_BASE = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
)
KOKORO_MODEL_FILES: dict[str, str] = {
    "int8": "kokoro-v1.0.int8.onnx",
    "fp32": "kokoro-v1.0.onnx",
}
KOKORO_VOICES_FILENAME = "voices-v1.0.bin"


def default_kokoro_cache_dir() -> Path:
    """Resolve the local cache directory for optional Kokoro ONNX model assets."""
    env_dir = os.environ.get("STUDIO_KOKORO_CACHE_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".cache" / "beyond-the-unknown-studio" / "kokoro").resolve()


def _download_file(url: str, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = destination.with_suffix(destination.suffix + ".tmp")
    if tmp_path.exists():
        tmp_path.unlink()
    try:
        with urllib.request.urlopen(url, timeout=60) as resp, tmp_path.open("wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
        if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise TTSProviderError(f"Downloaded empty Kokoro file from {url}")
        tmp_path.replace(destination)
        return destination
    except Exception as exc:
        if tmp_path.exists():
            tmp_path.unlink()
        raise TTSProviderError(f"Failed to download {url}: {exc}") from exc


def setup_kokoro_models(
    *,
    cache_dir: Path | None = None,
    variant: str = "int8",
    force: bool = False,
) -> tuple[Path, Path]:
    """Explicitly download and cache Kokoro ONNX model and voices binary."""
    if variant not in KOKORO_MODEL_FILES:
        raise TTSProviderError(
            f"Unsupported Kokoro model variant '{variant}'. Choose 'int8' or 'fp32'."
        )
    target_dir = (cache_dir or default_kokoro_cache_dir()).expanduser().resolve()
    model_name = KOKORO_MODEL_FILES[variant]
    model_path = target_dir / model_name
    voices_path = target_dir / KOKORO_VOICES_FILENAME

    if force or not model_path.is_file() or model_path.stat().st_size == 0:
        _download_file(f"{KOKORO_RELEASE_BASE}/{model_name}", model_path)
    if force or not voices_path.is_file() or voices_path.stat().st_size == 0:
        _download_file(f"{KOKORO_RELEASE_BASE}/{KOKORO_VOICES_FILENAME}", voices_path)

    return model_path, voices_path


def _map_kokoro_lang(language: str) -> str:
    lowered = language.lower()
    if lowered.startswith("en-gb"):
        return "en-gb"
    if lowered.startswith("en"):
        return "en-us"
    return lowered


class KokoroTTSProvider:
    """Optional local CPU TTSProvider backed by `kokoro-onnx` and `soundfile`."""

    def __init__(
        self,
        *,
        model_path: Path | None = None,
        voices_path: Path | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self.cache_dir = (cache_dir or default_kokoro_cache_dir()).expanduser().resolve()
        self._explicit_model = model_path
        self._explicit_voices = voices_path
        self._kokoro: Any = None
        self._loaded_pair: tuple[Path, Path] | None = None

    @property
    def name(self) -> str:
        return TTSProviderType.KOKORO.value

    def resolve_model_files(self) -> tuple[Path | None, Path | None]:
        """Locate cached Kokoro model and voices files without downloading."""
        if self._explicit_model is not None and self._explicit_voices is not None:
            return (
                self._explicit_model if self._explicit_model.is_file() else None,
                self._explicit_voices if self._explicit_voices.is_file() else None,
            )

        voices = self.cache_dir / KOKORO_VOICES_FILENAME
        model: Path | None = None
        for filename in (KOKORO_MODEL_FILES["int8"], KOKORO_MODEL_FILES["fp32"]):
            candidate = self.cache_dir / filename
            if candidate.is_file() and candidate.stat().st_size > 0:
                model = candidate
                break
        return model, (voices if voices.is_file() and voices.stat().st_size > 0 else None)

    def _ensure_loaded(self) -> Any:
        try:
            from kokoro_onnx import Kokoro
        except ImportError as exc:
            raise TTSProviderError(
                "Optional Kokoro dependencies are not installed. Install with: "
                "pip install -e '.[kokoro]'"
            ) from exc

        model_path, voices_path = self.resolve_model_files()
        if model_path is None or voices_path is None:
            raise TTSProviderError(
                f"Kokoro model files not found in {self.cache_dir}. "
                "Run 'studio audio setup-kokoro' explicitly to download and cache them."
            )

        pair = (model_path.resolve(), voices_path.resolve())
        if self._kokoro is not None and self._loaded_pair == pair:
            return self._kokoro

        try:
            self._kokoro = Kokoro(str(pair[0]), str(pair[1]))
            self._loaded_pair = pair
            return self._kokoro
        except Exception as exc:
            raise TTSProviderError(
                f"Failed to load Kokoro ONNX model from {pair[0]}: {exc}"
            ) from exc

    def get_capabilities(self) -> TTSCapabilities:
        return TTSCapabilities(
            provider=TTSProviderType.KOKORO,
            supports_word_timing=False,
            supports_pitch=False,
            supports_rate=True,
            supports_volume=False,
            is_local=True,
            requires_network=False,
            requires_api_key=False,
        )

    def health_check(self) -> tuple[bool, str]:
        try:
            import kokoro_onnx  # noqa: F401
            import soundfile  # noqa: F401
        except ImportError:
            return (
                False,
                "Optional packages 'kokoro-onnx' and 'soundfile' not installed (pip install -e '.[kokoro]').",
            )

        model_path, voices_path = self.resolve_model_files()
        if model_path is None or voices_path is None:
            return (
                False,
                f"Kokoro packages installed, but model files missing in {self.cache_dir}. "
                "Run 'studio audio setup-kokoro' to download them.",
            )
        return True, f"Kokoro local CPU ready (model={model_path.name}, voices={voices_path.name})."

    def list_voices(self, language: str | None = None) -> list[VoiceInfo]:
        kokoro = self._ensure_loaded()
        voices: list[VoiceInfo] = []
        lang_filter = language.lower() if language else None
        for vid in kokoro.get_voices():
            inferred_lang = "en-gb" if vid.startswith("b") else "en-us"
            if lang_filter and not inferred_lang.startswith(lang_filter[:2]):
                continue
            gender = "Female" if len(vid) > 1 and vid[1] == "f" else "Male"
            voices.append(
                VoiceInfo(
                    voice_id=vid,
                    name=vid,
                    language=inferred_lang,
                    gender=gender,
                    provider=TTSProviderType.KOKORO,
                    metadata={"local_onnx": True},
                )
            )
        return voices

    def _model_version(self) -> str:
        model_path, _ = self.resolve_model_files()
        return model_path.name if model_path else "kokoro-v1.0"

    def generate_segment(self, request: TTSSegmentRequest) -> SegmentSynthesisResult:
        try:
            import soundfile as sf
        except ImportError as exc:
            raise TTSProviderError(
                "Package 'soundfile' not installed (pip install -e '.[kokoro]')."
            ) from exc

        kokoro = self._ensure_loaded()
        available = set(kokoro.get_voices())
        if request.voice not in available:
            raise TTSProviderError(
                f"Voice '{request.voice}' not found in Kokoro voices binary. "
                "Run 'studio audio voices --provider kokoro' to list valid voices."
            )

        synth_text = apply_pronunciations(request.text, [], request.pronunciations)
        lang_code = _map_kokoro_lang(request.language)

        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_wav = request.output_path.with_suffix(".tmp.wav")
        if temp_wav.exists():
            temp_wav.unlink()

        try:
            samples, sample_rate = kokoro.create(
                synth_text,
                voice=request.voice,
                speed=float(request.speed),
                lang=lang_code,
            )
            sf.write(str(temp_wav), samples, int(sample_rate), subtype="PCM_16")
            if not temp_wav.is_file() or temp_wav.stat().st_size == 0:
                raise TTSProviderError("Kokoro produced an empty audio file.")
            temp_wav.replace(request.output_path)
        except TTSProviderError:
            if temp_wav.exists():
                temp_wav.unlink()
            raise
        except Exception as exc:
            if temp_wav.exists():
                temp_wav.unlink()
            raise TTSProviderError(
                f"Kokoro synthesis failed for segment '{request.segment_id}': {exc}"
            ) from exc

        duration_seconds = float(len(samples)) / float(sample_rate)
        if duration_seconds <= 0.0:
            raise TTSProviderError("Kokoro synthesized zero-duration audio.")

        checksum = compute_sha256(request.output_path)
        rel_path = (
            str(request.output_path.resolve().relative_to(request.project_dir.resolve()))
            if request.project_dir is not None
            and request.output_path.resolve().is_relative_to(request.project_dir.resolve())
            else str(request.output_path)
        )
        model_ver = self._model_version()
        cache_key = compute_segment_cache_key(
            text=request.text,
            provider=self.name,
            voice=request.voice,
            language=request.language,
            speed=request.speed,
            pitch=request.pitch,
            volume=request.volume,
            model_version=model_ver,
            pronunciations=request.pronunciations,
            emotion=request.emotion,
            style=request.style,
        )
        return SegmentSynthesisResult(
            segment_id=request.segment_id,
            audio_path=rel_path,
            sample_rate=int(sample_rate),
            channels=1,
            duration_seconds=round(duration_seconds, 4),
            voice_id=request.voice,
            provider=TTSProviderType.KOKORO,
            cache_key=cache_key,
            cached=False,
            settings={
                "language": lang_code,
                "speed": request.speed,
                "model": model_ver,
            },
            word_timings=[],
            checksum=checksum,
        )

    def generate_script(
        self,
        script: NarrationScript,
        output_dir: Path,
        *,
        cache: NarrationCache | None = None,
        project_dir: Path | None = None,
    ) -> list[SegmentSynthesisResult]:
        # Pre-load model once before iterating through segments
        self._ensure_loaded()
        results: list[SegmentSynthesisResult] = []
        model_ver = self._model_version()

        for seg in script.segments:
            speed = seg.speed if seg.speed is not None else script.speed
            pitch = seg.pitch if seg.pitch is not None else script.pitch
            volume = seg.volume if seg.volume is not None else script.volume
            pronunciations = [*script.pronunciations, *seg.pronunciations]

            cache_key = compute_segment_cache_key(
                text=seg.text,
                provider=self.name,
                voice=script.voice,
                language=script.language,
                speed=speed,
                pitch=pitch,
                volume=volume,
                model_version=model_ver,
                pronunciations=pronunciations,
                emotion=seg.emotion,
                style=seg.style,
            )

            if cache is not None:
                cached = cache.get(cache_key)
                if cached is not None:
                    results.append(cached.model_copy(update={"segment_id": seg.id}))
                    continue
                target_path = cache.target_path_for(seg.id, cache_key, "wav")
            else:
                target_path = output_dir / f"{seg.id}.wav"

            synth_res = self.generate_segment(
                TTSSegmentRequest(
                    segment_id=seg.id,
                    text=seg.text,
                    language=script.language,
                    voice=script.voice,
                    output_path=target_path,
                    project_dir=project_dir,
                    speed=speed,
                    pitch=pitch,
                    volume=volume,
                    pronunciations=pronunciations,
                    emotion=seg.emotion,
                    style=seg.style,
                )
            )
            if cache is not None:
                synth_res = cache.put(synth_res)
            results.append(synth_res)

        return results
