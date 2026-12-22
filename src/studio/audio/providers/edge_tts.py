"""Microsoft Edge TTS provider (unofficial online speech service via edge-tts)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import importlib.metadata
from pathlib import Path
from typing import Any, Coroutine, TypeVar

from studio.audio.base import TTSProviderError
from studio.audio.cache import NarrationCache, compute_segment_cache_key
from studio.audio.models import (
    NarrationScript,
    SegmentSynthesisResult,
    TTSCapabilities,
    TTSProviderType,
    VoiceInfo,
    WordTiming,
)
from studio.audio.providers.base import (
    TTSSegmentRequest,
    apply_pronunciations,
    probe_audio_file,
)
from studio.publishing.approvals import compute_sha256

T = TypeVar("T")
TICKS_PER_SECOND = 10_000_000.0


def _run_async(coro: Coroutine[Any, Any, T]) -> T:
    """Execute an async coroutine safely from synchronous CLI/engine calls."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _format_rate(speed: float) -> str:
    pct = round((speed - 1.0) * 100)
    return f"{pct:+d}%"


def _format_volume(volume: float) -> str:
    pct = round((volume - 1.0) * 100)
    return f"{pct:+d}%"


def _format_pitch(pitch: str) -> str:
    if pitch.endswith(("Hz", "st", "%")):
        return pitch
    return "+0Hz"


class EdgeTTSProvider:
    """TTSProvider backed by the Python `edge-tts` package."""

    @property
    def name(self) -> str:
        return TTSProviderType.EDGE_TTS.value

    def _model_version(self) -> str:
        try:
            ver = importlib.metadata.version("edge-tts")
        except importlib.metadata.PackageNotFoundError:
            ver = "unknown"
        return f"edge-tts-{ver}"

    def get_capabilities(self) -> TTSCapabilities:
        return TTSCapabilities(
            provider=TTSProviderType.EDGE_TTS,
            supports_word_timing=True,
            supports_pitch=True,
            supports_rate=True,
            supports_volume=True,
            is_local=False,
            requires_network=True,
            requires_api_key=False,
        )

    def health_check(self) -> tuple[bool, str]:
        try:
            import edge_tts  # noqa: F401

            return (
                True,
                f"{self._model_version()} installed (unofficial online Microsoft speech interface; requires network).",
            )
        except ImportError:
            return (
                False,
                "Package 'edge-tts' is not installed. Run: pip install 'edge-tts>=7.0,<8.0'",
            )

    def list_voices(self, language: str | None = None) -> list[VoiceInfo]:
        try:
            import edge_tts
        except ImportError as exc:
            raise TTSProviderError(
                "Package 'edge-tts' is not installed. Install it into the virtual environment first."
            ) from exc

        try:
            raw_voices = _run_async(edge_tts.list_voices())
        except Exception as exc:
            raise TTSProviderError(
                f"Failed to fetch Edge TTS voice list (network/service error): {exc}"
            ) from exc

        lang_filter = language.lower() if language else None
        results: list[VoiceInfo] = []
        for item in raw_voices:
            locale = str(item.get("Locale", ""))
            if lang_filter and not locale.lower().startswith(lang_filter):
                continue
            results.append(
                VoiceInfo(
                    voice_id=str(item.get("ShortName", item.get("Name", ""))),
                    name=str(item.get("FriendlyName", item.get("ShortName", ""))),
                    language=locale,
                    gender=str(item.get("Gender", "")) or None,
                    provider=TTSProviderType.EDGE_TTS,
                    metadata={
                        "status": item.get("Status"),
                        "voice_tag": item.get("VoiceTag", {}),
                    },
                )
            )
        return sorted(results, key=lambda v: (v.language, v.voice_id))

    def generate_segment(self, request: TTSSegmentRequest) -> SegmentSynthesisResult:
        try:
            import edge_tts
        except ImportError as exc:
            raise TTSProviderError("Package 'edge-tts' is not installed.") from exc

        synth_text = apply_pronunciations(request.text, [], request.pronunciations)
        rate_str = _format_rate(request.speed)
        vol_str = _format_volume(request.volume)
        pitch_str = _format_pitch(request.pitch)

        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = request.output_path.with_suffix(".tmp.mp3")
        if temp_path.exists():
            temp_path.unlink()

        async def _synthesize() -> list[WordTiming]:
            comm = edge_tts.Communicate(
                synth_text,
                voice=request.voice,
                rate=rate_str,
                volume=vol_str,
                pitch=pitch_str,
                boundary="WordBoundary",
            )
            word_timings: list[WordTiming] = []
            with temp_path.open("wb") as audio_handle:
                async for chunk in comm.stream():
                    ctype = chunk.get("type")
                    if ctype == "audio":
                        data = chunk.get("data", b"")
                        if data:
                            audio_handle.write(data)
                    elif ctype == "WordBoundary":
                        word_txt = str(chunk.get("text", "")).strip()
                        offset = float(chunk.get("offset", 0.0))
                        dur = float(chunk.get("duration", 0.0))
                        if word_txt and dur >= 0.0:
                            start_s = max(0.0, offset / TICKS_PER_SECOND)
                            end_s = max(start_s, (offset + dur) / TICKS_PER_SECOND)
                            word_timings.append(
                                WordTiming(
                                    word=word_txt,
                                    start_seconds=round(start_s, 4),
                                    end_seconds=round(end_s, 4),
                                )
                            )
            return word_timings

        try:
            timings = _run_async(_synthesize())
            if not temp_path.is_file() or temp_path.stat().st_size == 0:
                raise TTSProviderError(
                    f"Edge TTS returned no audio for voice '{request.voice}' on segment '{request.segment_id}'."
                )
            temp_path.replace(request.output_path)
        except TTSProviderError:
            if temp_path.exists():
                temp_path.unlink()
            raise
        except Exception as exc:
            if temp_path.exists():
                temp_path.unlink()
            raise TTSProviderError(
                f"Edge TTS synthesis failed for segment '{request.segment_id}' with voice "
                f"'{request.voice}': {exc}. Verify network connectivity and voice name via "
                "'studio audio voices --provider edge_tts'."
            ) from exc

        stream_info = probe_audio_file(request.output_path)
        checksum = compute_sha256(request.output_path)
        rel_path = (
            str(request.output_path.resolve().relative_to(request.project_dir.resolve()))
            if request.project_dir is not None
            and request.output_path.resolve().is_relative_to(request.project_dir.resolve())
            else str(request.output_path)
        )
        cache_key = compute_segment_cache_key(
            text=request.text,
            provider=self.name,
            voice=request.voice,
            language=request.language,
            speed=request.speed,
            pitch=request.pitch,
            volume=request.volume,
            model_version=self._model_version(),
            pronunciations=request.pronunciations,
            emotion=request.emotion,
            style=request.style,
        )

        return SegmentSynthesisResult(
            segment_id=request.segment_id,
            audio_path=rel_path,
            sample_rate=stream_info.sample_rate,
            channels=stream_info.channels,
            duration_seconds=stream_info.duration_seconds,
            voice_id=request.voice,
            provider=TTSProviderType.EDGE_TTS,
            cache_key=cache_key,
            cached=False,
            settings={
                "language": request.language,
                "speed": request.speed,
                "pitch": request.pitch,
                "volume": request.volume,
                "rate_arg": rate_str,
                "volume_arg": vol_str,
                "pitch_arg": pitch_str,
            },
            word_timings=timings,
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
                target_path = cache.target_path_for(seg.id, cache_key, "mp3")
            else:
                target_path = output_dir / f"{seg.id}.mp3"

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
