"""Voice-aware timing and spoken-word budget calculations for Shorts scripts."""

from __future__ import annotations

import re

from studio.intelligence.models import WordBudget

# Empirical baseline speaking rates (words per second at speed=1.0) per voice/language
VOICE_BASE_WPS: dict[str, float] = {
    "en-US-AndrewNeural": 2.55,
    "en-US-AriaNeural": 2.65,
    "en-US-GuyNeural": 2.50,
    "en-US-JennyNeural": 2.60,
    "en-GB-RyanNeural": 2.48,
    "af_heart": 2.50,
    "af_bella": 2.55,
    "am_adam": 2.45,
}

LANGUAGE_FALLBACK_WPS: dict[str, float] = {
    "en": 2.55,
    "es": 2.75,
    "fr": 2.65,
    "de": 2.35,
}


def resolve_effective_wps(*, voice: str, language: str, speed: float) -> float:
    """Return effective words per second adjusted for voice profile and speed."""
    base = VOICE_BASE_WPS.get(voice)
    if base is None:
        lang_prefix = language.split("-")[0].lower()
        base = LANGUAGE_FALLBACK_WPS.get(lang_prefix, 2.55)
    return round(base * max(0.5, min(2.0, speed)), 3)


def _count_syllables_approx(word: str) -> int:
    cleaned = re.sub(r"[^a-zA-Z]", "", word.lower())
    if not cleaned:
        return 1
    groups = re.findall(r"[aeiouy]+", cleaned)
    count = len(groups)
    if cleaned.endswith("e") and count > 1:
        count -= 1
    return max(1, count)


def estimate_segment_duration_seconds(
    text: str,
    *,
    voice: str,
    language: str,
    speed: float,
    pause_before_ms: int = 0,
    pause_after_ms: int = 0,
) -> float:
    """Estimate spoken duration from word/syllable density, voice rate, and pauses."""
    words = [w for w in text.split() if w.strip()]
    if not words:
        return round((pause_before_ms + pause_after_ms) / 1000.0, 3)

    effective_wps = resolve_effective_wps(voice=voice, language=language, speed=speed)
    avg_syllables = sum(_count_syllables_approx(w) for w in words) / len(words)
    # Adjust slightly when words are noticeably polysyllabic (> 1.75 syllables/word)
    syllable_factor = 1.0 + max(-0.1, min(0.35, (avg_syllables - 1.55) * 0.28))
    punctuation_pauses = 0.14 * sum(1 for w in words[:-1] if w.endswith((",", ";", ":", ".", "!", "?")))

    speech_seconds = (len(words) / effective_wps) * syllable_factor + punctuation_pauses
    total_seconds = speech_seconds + (pause_before_ms + pause_after_ms) / 1000.0
    return round(max(0.4, total_seconds), 3)


def calculate_word_budget(
    *,
    target_duration_seconds: float,
    voice: str,
    language: str,
    speed: float,
    segment_count: int = 4,
    avg_pause_ms: int = 250,
) -> WordBudget:
    """Compute realistic word budget leaving headroom for pauses and visual transitions."""
    total_pause_s = round((segment_count * avg_pause_ms) / 1000.0, 3)
    available_speech_s = max(1.0, round(target_duration_seconds - total_pause_s - 0.5, 3))
    effective_wps = resolve_effective_wps(voice=voice, language=language, speed=speed)

    max_words = max(6, int(available_speech_s * effective_wps))
    recommended_words = max(5, int(max_words * 0.88))
    return WordBudget(
        target_duration_seconds=target_duration_seconds,
        total_pause_seconds=total_pause_s,
        available_speech_seconds=available_speech_s,
        effective_words_per_second=effective_wps,
        max_words=max_words,
        recommended_words=recommended_words,
    )
