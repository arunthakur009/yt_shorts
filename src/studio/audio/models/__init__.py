"""Public exports for Stage 3 audio, narration, timeline, and subtitle schemas."""

from studio.audio.models.audio import (
    AudioAssetEntry,
    AudioAssetLibrary,
    AudioMixSpec,
    AudioProjectManifest,
    AudioQualityReport,
    AudioTimelinePlan,
    MusicTrackConfig,
    SegmentSynthesisResult,
    SFXTrackConfig,
    TimelineNarrationClip,
    TimelineTrackClip,
    TTSCapabilities,
    VoiceInfo,
    VolumeAutomationPoint,
    WordTiming,
)
from studio.audio.models.script import (
    NarrationScript,
    NarrationSegment,
    PronunciationOverride,
    TTSProviderType,
)
from studio.audio.models.subtitle import (
    SubtitleCue,
    SubtitleDocument,
    SubtitleMode,
    SubtitleStyle,
)

__all__ = [
    "AudioAssetEntry",
    "AudioAssetLibrary",
    "AudioMixSpec",
    "AudioProjectManifest",
    "AudioQualityReport",
    "AudioTimelinePlan",
    "MusicTrackConfig",
    "NarrationScript",
    "NarrationSegment",
    "PronunciationOverride",
    "SFXTrackConfig",
    "SegmentSynthesisResult",
    "SubtitleCue",
    "SubtitleDocument",
    "SubtitleMode",
    "SubtitleStyle",
    "TTSCapabilities",
    "TTSProviderType",
    "TimelineNarrationClip",
    "TimelineTrackClip",
    "VoiceInfo",
    "VolumeAutomationPoint",
    "WordTiming",
]
