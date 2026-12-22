"""Stage 4 scriptwriting and voice-aware timing engine."""

from studio.intelligence.scripting.engine import (
    ScriptDurationExceededError,
    ScriptwritingEngine,
)
from studio.intelligence.scripting.structures import (
    calculate_word_budget,
    estimate_segment_duration_seconds,
    resolve_effective_wps,
)

__all__ = [
    "ScriptDurationExceededError",
    "ScriptwritingEngine",
    "calculate_word_budget",
    "estimate_segment_duration_seconds",
    "resolve_effective_wps",
]
