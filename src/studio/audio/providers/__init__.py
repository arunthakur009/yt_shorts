"""TTS provider protocols, factory resolution, and implementations."""

from __future__ import annotations

from studio.audio.base import TTSProviderError
from studio.audio.models import TTSProviderType
from studio.audio.providers.base import (
    AudioStreamInfo,
    TTSProvider,
    TTSSegmentRequest,
    apply_pronunciations,
    probe_audio_file,
)
from studio.audio.providers.edge_tts import EdgeTTSProvider
from studio.audio.providers.kokoro import (
    KokoroTTSProvider,
    default_kokoro_cache_dir,
    setup_kokoro_models,
)

SUPPORTED_TTS_PROVIDERS: tuple[str, ...] = ("edge_tts", "kokoro")


def resolve_tts_provider(provider: str | TTSProviderType) -> TTSProvider:
    """Instantiate a TTS provider by name ('edge_tts' or 'kokoro')."""
    key = provider.value if isinstance(provider, TTSProviderType) else provider.strip().lower()
    if key == "edge_tts":
        return EdgeTTSProvider()
    if key == "kokoro":
        return KokoroTTSProvider()
    raise TTSProviderError(
        f"Unsupported TTS provider '{provider}'. Supported: {', '.join(SUPPORTED_TTS_PROVIDERS)}."
    )


__all__ = [
    "AudioStreamInfo",
    "EdgeTTSProvider",
    "KokoroTTSProvider",
    "SUPPORTED_TTS_PROVIDERS",
    "TTSProvider",
    "TTSSegmentRequest",
    "apply_pronunciations",
    "default_kokoro_cache_dir",
    "probe_audio_file",
    "resolve_tts_provider",
    "setup_kokoro_models",
]
