"""Timed subtitle generator supporting provider word boundaries and measured durations."""

from __future__ import annotations

import re
import textwrap
from pathlib import Path

from studio.audio.base import SubtitleError
from studio.audio.models import (
    NarrationScript,
    SubtitleCue,
    SubtitleDocument,
    SubtitleMode,
    SubtitleStyle,
    TimelineNarrationClip,
    WordTiming,
)
from studio.audio.subtitles.srt import format_srt
from studio.audio.subtitles.vtt import format_vtt


def _wrap_caption(text: str, style: SubtitleStyle) -> str:
    lines = textwrap.wrap(
        " ".join(text.split()),
        width=style.max_chars_per_line,
        break_long_words=True,
        break_on_hyphens=False,
    )
    if not lines:
        return text.strip()
    if len(lines) > style.max_lines:
        kept = lines[: style.max_lines]
        return "\n".join(kept)
    return "\n".join(lines)


def _split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text.strip()) if p.strip()]
    return parts if parts else [text.strip()]


def _split_phrases(text: str, max_chars: int) -> list[str]:
    words = text.split()
    if not words:
        return []
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for word in words:
        add_len = len(word) if not cur else len(word) + 1
        if cur and cur_len + add_len > max_chars:
            chunks.append(" ".join(cur))
            cur = [word]
            cur_len = len(word)
        else:
            cur.append(word)
            cur_len += add_len
            if word.endswith((",", ";", ":", ".", "!", "?")) and cur_len >= max_chars * 0.55:
                chunks.append(" ".join(cur))
                cur = []
                cur_len = 0
    if cur:
        chunks.append(" ".join(cur))
    return chunks


class SubtitleGenerator:
    """Builds validated SubtitleDocument, SRT, VTT, and JSON timing files."""

    @staticmethod
    def _cues_from_word_boundaries(
        *,
        clip: TimelineNarrationClip,
        mode: SubtitleMode,
        style: SubtitleStyle,
    ) -> list[tuple[float, float, str, list[WordTiming]]]:
        """Group real provider word boundaries into timed caption cues."""
        shifted_words: list[WordTiming] = []
        for wt in clip.word_timings:
            s = round(clip.start_seconds + wt.start_seconds, 4)
            e = round(min(clip.end_seconds, clip.start_seconds + wt.end_seconds), 4)
            if e <= s:
                e = round(min(clip.end_seconds, s + 0.05), 4)
            if e > s:
                shifted_words.append(WordTiming(word=wt.word, start_seconds=s, end_seconds=e))

        if not shifted_words:
            return []

        max_cue_chars = style.max_chars_per_line * style.max_lines
        groups: list[list[WordTiming]] = []
        current: list[WordTiming] = []
        cur_chars = 0

        for wt in shifted_words:
            w_len = len(wt.word) if not current else len(wt.word) + 1
            cur_span = (wt.end_seconds - current[0].start_seconds) if current else 0.0
            sentence_end = current[-1].word.endswith((".", "!", "?")) if current else False

            should_break = False
            if current:
                if mode == "sentence":
                    should_break = sentence_end or (
                        cur_chars + w_len > max_cue_chars
                        and cur_span >= style.min_duration_seconds
                    )
                else:
                    should_break = (
                        cur_chars + w_len > max_cue_chars
                        or cur_span > style.max_duration_seconds
                        or (
                            sentence_end
                            and (current[-1].end_seconds - current[0].start_seconds)
                            >= style.min_duration_seconds
                        )
                    )

            if should_break:
                groups.append(current)
                current = [wt]
                cur_chars = len(wt.word)
            else:
                current.append(wt)
                cur_chars += w_len

        if current:
            groups.append(current)

        cues: list[tuple[float, float, str, list[WordTiming]]] = []
        for idx, grp in enumerate(groups):
            start_s = grp[0].start_seconds
            end_s = grp[-1].end_seconds
            # Enforce minimum display duration without overlapping next cue or segment end
            next_limit = (
                groups[idx + 1][0].start_seconds if idx + 1 < len(groups) else clip.end_seconds
            )
            if end_s - start_s < style.min_duration_seconds:
                end_s = min(next_limit, start_s + style.min_duration_seconds)
            if end_s <= start_s:
                end_s = min(next_limit, start_s + 0.05)
            text = _wrap_caption(" ".join(w.word for w in grp), style)
            cues.append(
                (
                    round(start_s, 3),
                    round(end_s, 3),
                    text,
                    grp if mode == "word_highlight" else [],
                )
            )
        return cues

    @staticmethod
    def _cues_from_measured_duration(
        *,
        clip: TimelineNarrationClip,
        segment_text: str,
        mode: SubtitleMode,
        style: SubtitleStyle,
    ) -> list[tuple[float, float, str, list[WordTiming]]]:
        """Fallback sentence/phrase cues using measured segment audio duration (no fake word times)."""
        max_cue_chars = style.max_chars_per_line * style.max_lines
        if mode == "sentence":
            chunks = _split_sentences(segment_text)
        else:
            chunks = _split_phrases(segment_text, max_cue_chars)
        if not chunks:
            return []

        total_dur = clip.duration_seconds
        weights = [max(1, len(c)) for c in chunks]
        total_weight = sum(weights)

        cues: list[tuple[float, float, str, list[WordTiming]]] = []
        cursor = clip.start_seconds
        for idx, (chunk, weight) in enumerate(zip(chunks, weights)):
            if idx == len(chunks) - 1:
                end_s = clip.end_seconds
            else:
                share = total_dur * (weight / total_weight)
                share = max(min(share, style.max_duration_seconds), min(style.min_duration_seconds, total_dur / len(chunks)))
                end_s = min(clip.end_seconds - 0.02 * (len(chunks) - idx - 1), cursor + share)
            if end_s <= cursor:
                end_s = min(clip.end_seconds, cursor + 0.05)
            cues.append((round(cursor, 3), round(end_s, 3), _wrap_caption(chunk, style), []))
            cursor = end_s
        return cues

    def generate(
        self,
        *,
        project_id: str,
        script: NarrationScript,
        narration_clips: list[TimelineNarrationClip],
        mode: SubtitleMode = "phrase",
        style: SubtitleStyle | None = None,
    ) -> SubtitleDocument:
        """Generate a validated SubtitleDocument from synthesized clips on the timeline."""
        active_style = style or SubtitleStyle()
        seg_by_id = {seg.id: seg for seg in script.segments}
        cues: list[SubtitleCue] = []
        cue_index = 1
        prev_end = 0.0

        for clip in narration_clips:
            seg = seg_by_id.get(clip.segment_id)
            seg_text = seg.text if seg is not None else clip.segment_id

            if clip.word_timings:
                raw_cues = self._cues_from_word_boundaries(
                    clip=clip,
                    mode=mode,
                    style=active_style,
                )
                source = "provider_word_boundary"
            else:
                raw_cues = self._cues_from_measured_duration(
                    clip=clip,
                    segment_text=seg_text,
                    mode=mode,
                    style=active_style,
                )
                source = "measured_segment_duration"

            for start_s, end_s, text, words in raw_cues:
                safe_start = max(prev_end, max(0.0, start_s))
                safe_end = max(safe_start + 0.05, end_s)
                if safe_end > clip.end_seconds + 0.05 and safe_start < clip.end_seconds:
                    safe_end = max(safe_start + 0.05, clip.end_seconds)
                cues.append(
                    SubtitleCue(
                        index=cue_index,
                        segment_id=clip.segment_id,
                        start_seconds=round(safe_start, 3),
                        end_seconds=round(safe_end, 3),
                        text=text,
                        words=words,
                        timing_source=source,  # type: ignore[arg-type]
                    )
                )
                prev_end = round(safe_end, 3)
                cue_index += 1

        if not cues:
            raise SubtitleError("No subtitle cues could be generated from narration clips.")

        return SubtitleDocument(
            project_id=project_id,
            script_id=script.script_id,
            mode=mode,
            style=active_style,
            cues=cues,
        )

    @staticmethod
    def write_files(
        *,
        document: SubtitleDocument,
        output_dir: Path,
        stem: str = "subtitles",
    ) -> dict[str, Path]:
        """Write UTF-8 JSON, SRT, and WebVTT subtitle artifacts to `output_dir`."""
        output_dir.mkdir(parents=True, exist_ok=True)
        json_path = output_dir / f"{stem}.json"
        srt_path = output_dir / f"{stem}.srt"
        vtt_path = output_dir / f"{stem}.vtt"

        json_path.write_text(document.model_dump_json(indent=2) + "\n", encoding="utf-8")
        srt_path.write_text(format_srt(document), encoding="utf-8")
        vtt_path.write_text(format_vtt(document), encoding="utf-8")
        return {"json": json_path, "srt": srt_path, "vtt": vtt_path}
