"""Common TTS provider protocol, request models, and audio stream probing."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from studio.audio.base import TTSProviderError
from studio.audio.cache import NarrationCache
from studio.audio.models import (
    NarrationScript,
    PronunciationOverride,
    SegmentSynthesisResult,
    TTSCapabilities,
    VoiceInfo,
)


@dataclass(frozen=True)
class AudioStreamInfo:
    """Technical metadata probed from an audio file via ffprobe."""

    duration_seconds: float
    sample_rate: int
    channels: int
    codec_name: str
    size_bytes: int


def probe_audio_file(audio_path: Path, *, ffprobe_bin: str | None = None) -> AudioStreamInfo:
    """Inspect an audio file with ffprobe and return stream metadata."""
    resolved = ffprobe_bin or shutil.which("ffprobe")
    if not resolved:
        raise TTSProviderError("ffprobe executable not found on PATH.")
    if not audio_path.is_file() or audio_path.stat().st_size == 0:
        raise TTSProviderError(f"Audio file is missing or empty: {audio_path}")

    proc = subprocess.run(
        [
            resolved,
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(audio_path),
        ],
        shell=False,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise TTSProviderError(f"ffprobe failed on {audio_path}: {proc.stderr.strip()}")
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise TTSProviderError(f"Invalid ffprobe JSON for {audio_path}: {exc}") from exc

    stream = next(
        (s for s in payload.get("streams", []) if s.get("codec_type") == "audio"),
        None,
    )
    if stream is None:
        raise TTSProviderError(f"No audio stream detected in {audio_path}.")

    fmt = payload.get("format", {})
    duration_raw = stream.get("duration") or fmt.get("duration") or "0"
    duration = float(duration_raw)
    if duration <= 0.0:
        raise TTSProviderError(f"Invalid audio duration ({duration}s) for {audio_path}.")

    return AudioStreamInfo(
        duration_seconds=duration,
        sample_rate=int(stream.get("sample_rate", 0)),
        channels=int(stream.get("channels", 1)),
        codec_name=str(stream.get("codec_name", "")),
        size_bytes=audio_path.stat().st_size,
    )


def apply_pronunciations(
    text: str,
    script_overrides: list[PronunciationOverride],
    segment_overrides: list[PronunciationOverride],
) -> str:
    """Apply script and segment pronunciation overrides cleanly prior to synthesis."""
    result = text
    for override in [*script_overrides, *segment_overrides]:
        pattern = re.compile(rf"(?<!\w){re.escape(override.term)}(?!\w)")
        result = pattern.sub(override.replacement, result)
    return result


@dataclass(frozen=True)
class TTSSegmentRequest:
    """Typed synthesis request for a single narration segment."""

    segment_id: str
    text: str
    language: str
    voice: str
    output_path: Path
    project_dir: Path | None = None
    speed: float = 1.0
    pitch: str = "+0Hz"
    volume: float = 1.0
    pronunciations: list[PronunciationOverride] = field(default_factory=list)
    emotion: str | None = None
    style: str | None = None


@runtime_checkable
class TTSProvider(Protocol):
    """Protocol implemented by all narration TTS synthesis providers."""

    @property
    def name(self) -> str:
        """Unique provider identifier (e.g. 'edge_tts', 'kokoro')."""
        ...

    def get_capabilities(self) -> TTSCapabilities:
        """Return capability metadata for this provider."""
        ...

    def health_check(self) -> tuple[bool, str]:
        """Verify runtime/package/model readiness without synthesizing."""
        ...

    def list_voices(self, language: str | None = None) -> list[VoiceInfo]:
        """List available voices, optionally filtered by language prefix."""
        ...

    def generate_segment(self, request: TTSSegmentRequest) -> SegmentSynthesisResult:
        """Synthesize a single segment audio file and return measured metadata."""
        ...

    def generate_script(
        self,
        script: NarrationScript,
        output_dir: Path,
        *,
        cache: NarrationCache | None = None,
        project_dir: Path | None = None,
    ) -> list[SegmentSynthesisResult]:
        """Synthesize all segments of a NarrationScript, using segment-level cache."""
        ...
