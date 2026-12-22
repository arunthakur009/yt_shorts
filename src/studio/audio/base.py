"""Shared exceptions and constants for the Stage 3 audio & narration subsystem."""

from __future__ import annotations

AUDIO_SAMPLE_RATE = 48000
AUDIO_CHANNELS = 2
NARRATION_SCRIPT_FILENAME = "audio/narration_script.json"
AUDIO_ASSET_LIBRARY_FILENAME = "audio/audio_assets.json"
AUDIO_MANIFEST_FILENAME = "audio/audio_manifest.json"
AUDIO_MIX_SPEC_FILENAME = "audio/mix_spec.json"
FINAL_AUDIO_MIX_FILENAME = "audio/mix/final_mix.wav"
AUDIO_QA_REPORT_FILENAME = "quality/audio_qa_report.json"


class AudioError(Exception):
    """Base exception for the audio & narration engine."""


class TTSProviderError(AudioError):
    """Raised when a TTS provider fails health check, voice listing, or synthesis."""


class AudioCacheError(AudioError):
    """Raised when narration cache metadata or files cannot be verified."""


class SubtitleError(AudioError):
    """Raised when subtitle timing or formatting violates constraints."""


class AudioAssetError(AudioError):
    """Raised when music or SFX assets are missing, unsupported, or invalid."""


class AudioMixError(AudioError):
    """Raised when FFmpeg audio mixing or audiovisual synchronization fails."""


class AudioDurationMismatchError(AudioMixError):
    """Raised when narration exceeds video duration or alignment violates policy."""
