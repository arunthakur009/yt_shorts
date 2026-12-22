"""UTF-8 SubRip (.srt) subtitle formatter."""

from __future__ import annotations

from studio.audio.models import SubtitleDocument


def format_srt_timestamp(seconds: float) -> str:
    """Format seconds as `HH:MM:SS,mmm`."""
    total_ms = max(0, round(seconds * 1000))
    hours = total_ms // 3_600_000
    rem = total_ms % 3_600_000
    minutes = rem // 60_000
    rem %= 60_000
    secs = rem // 1000
    ms = rem % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_srt(document: SubtitleDocument) -> str:
    """Serialize a SubtitleDocument to UTF-8 SRT text."""
    blocks: list[str] = []
    for cue in document.cues:
        start_ts = format_srt_timestamp(cue.start_seconds)
        end_ts = format_srt_timestamp(cue.end_seconds)
        blocks.append(f"{cue.index}\n{start_ts} --> {end_ts}\n{cue.text}")
    return ("\n\n".join(blocks) + "\n") if blocks else ""
