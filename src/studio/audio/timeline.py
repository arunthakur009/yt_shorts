"""Independent audio timeline builder supporting narration, music, and SFX."""

from __future__ import annotations

from pathlib import Path

from studio.audio.assets import AudioAssetManager
from studio.audio.base import AudioDurationMismatchError, AudioError
from studio.audio.models import (
    AudioMixSpec,
    AudioTimelinePlan,
    NarrationScript,
    SegmentSynthesisResult,
    TimelineNarrationClip,
    TimelineTrackClip,
)
from studio.schemas import Storyboard


class AudioTimelineBuilder:
    """Computes an exact, renderer-independent AudioTimelinePlan."""

    @staticmethod
    def build(
        *,
        project_dir: Path,
        project_id: str,
        script: NarrationScript | None = None,
        segment_results: list[SegmentSynthesisResult] | None = None,
        mix_spec: AudioMixSpec | None = None,
        storyboard: Storyboard | None = None,
        target_video_duration: float | None = None,
    ) -> AudioTimelinePlan:
        """Assemble narration, music, and SFX clips onto one master timeline."""
        if script is not None and storyboard is not None:
            script.validate_against_storyboard(storyboard)

        scene_starts: dict[str, float] = {}
        if storyboard is not None:
            for scene in storyboard.scenes:
                scene_starts[scene.scene_id] = scene.start_time

        narration_clips: list[TimelineNarrationClip] = []
        cursor = 0.0
        if script is not None and segment_results:
            result_by_id = {res.segment_id: res for res in segment_results}
            for seg in script.segments:
                res = result_by_id.get(seg.id)
                if res is None:
                    raise AudioError(
                        f"Missing synthesized audio result for segment '{seg.id}'."
                    )
                start_s = cursor + (seg.pause_before_ms / 1000.0)
                if seg.scene_id and seg.scene_id in scene_starts:
                    # Respect scene start if later than current cursor so narration stays synced
                    start_s = max(start_s, scene_starts[seg.scene_id] + (seg.pause_before_ms / 1000.0))
                end_s = start_s + res.duration_seconds
                narration_clips.append(
                    TimelineNarrationClip(
                        segment_id=seg.id,
                        scene_id=seg.scene_id,
                        audio_path=res.audio_path,
                        start_seconds=round(start_s, 4),
                        end_seconds=round(end_s, 4),
                        duration_seconds=round(res.duration_seconds, 4),
                        pause_before_ms=seg.pause_before_ms,
                        pause_after_ms=seg.pause_after_ms,
                        word_timings=list(res.word_timings),
                    )
                )
                cursor = end_s + (seg.pause_after_ms / 1000.0)

        narration_end = round(cursor, 4)

        # Enforce explicit duration policy when video target is known
        overrun_policy = mix_spec.overrun_policy if mix_spec else "trim_music_only"
        if target_video_duration is not None:
            if narration_end > target_video_duration + 0.15:
                raise AudioDurationMismatchError(
                    f"Narration duration ({narration_end:.2f}s) exceeds target video duration "
                    f"({target_video_duration:.2f}s). Shorten narration or extend storyboard; "
                    "beyond-the-unknown-studio never silently truncates narration."
                )

        # Resolve SFX clips
        seg_starts = {clip.segment_id: clip.start_seconds for clip in narration_clips}
        sfx_clips: list[TimelineTrackClip] = []
        max_sfx_end = 0.0
        if mix_spec is not None:
            for sfx_cfg in mix_spec.sfx:
                entry, _ = AudioAssetManager.resolve_entry(
                    project_dir=project_dir,
                    project_id=project_id,
                    asset_id_or_path=sfx_cfg.asset_id,
                )
                if sfx_cfg.relative_to == "scene_start":
                    if not sfx_cfg.scene_id or sfx_cfg.scene_id not in scene_starts:
                        raise AudioError(
                            f"SFX '{sfx_cfg.sfx_id}' references unknown scene_id '{sfx_cfg.scene_id}'."
                        )
                    base_start = scene_starts[sfx_cfg.scene_id]
                elif sfx_cfg.relative_to == "narration_segment":
                    if not sfx_cfg.segment_id or sfx_cfg.segment_id not in seg_starts:
                        raise AudioError(
                            f"SFX '{sfx_cfg.sfx_id}' references unknown segment_id '{sfx_cfg.segment_id}'."
                        )
                    base_start = seg_starts[sfx_cfg.segment_id]
                else:
                    base_start = 0.0

                start_s = base_start + sfx_cfg.offset_seconds
                avail_dur = max(0.05, entry.duration_seconds - sfx_cfg.trim_start_seconds)
                dur_s = min(avail_dur, sfx_cfg.duration_seconds) if sfx_cfg.duration_seconds else avail_dur
                end_s = start_s + dur_s
                max_sfx_end = max(max_sfx_end, end_s)

                sfx_clips.append(
                    TimelineTrackClip(
                        clip_id=sfx_cfg.sfx_id,
                        kind="sfx",
                        asset_id=entry.asset_id,
                        audio_path=entry.relative_path,
                        start_seconds=round(start_s, 4),
                        end_seconds=round(end_s, 4),
                        duration_seconds=round(dur_s, 4),
                        trim_start_seconds=sfx_cfg.trim_start_seconds,
                        loop=False,
                        volume=sfx_cfg.volume,
                        fade_in_seconds=sfx_cfg.fade_in_seconds,
                        fade_out_seconds=sfx_cfg.fade_out_seconds,
                    )
                )

        content_end = max(narration_end, max_sfx_end)
        if target_video_duration is not None:
            total_duration = round(target_video_duration, 4)
        else:
            total_duration = round(max(content_end, 0.5), 4)

        music_clip: TimelineTrackClip | None = None
        if mix_spec is not None and mix_spec.music is not None:
            m_cfg = mix_spec.music
            entry, _ = AudioAssetManager.resolve_entry(
                project_dir=project_dir,
                project_id=project_id,
                asset_id_or_path=m_cfg.asset_id,
            )
            desired_end = (
                target_video_duration
                if target_video_duration is not None
                else max(content_end, m_cfg.start_seconds + (m_cfg.duration_seconds or entry.duration_seconds))
            )
            if m_cfg.duration_seconds is not None:
                raw_dur = m_cfg.duration_seconds
            elif m_cfg.loop:
                raw_dur = max(0.5, desired_end - m_cfg.start_seconds)
            else:
                raw_dur = max(0.2, entry.duration_seconds - m_cfg.trim_start_seconds)

            if target_video_duration is not None and m_cfg.start_seconds + raw_dur > target_video_duration + 0.15:
                if overrun_policy == "fail":
                    raise AudioDurationMismatchError(
                        f"Music end ({m_cfg.start_seconds + raw_dur:.2f}s) exceeds video duration "
                        f"({target_video_duration:.2f}s) under overrun_policy='fail'."
                    )
                raw_dur = max(0.2, target_video_duration - m_cfg.start_seconds)

            if target_video_duration is None:
                total_duration = round(max(total_duration, m_cfg.start_seconds + raw_dur), 4)

            music_clip = TimelineTrackClip(
                clip_id="background_music",
                kind="music",
                asset_id=entry.asset_id,
                audio_path=entry.relative_path,
                start_seconds=round(m_cfg.start_seconds, 4),
                end_seconds=round(m_cfg.start_seconds + raw_dur, 4),
                duration_seconds=round(raw_dur, 4),
                trim_start_seconds=m_cfg.trim_start_seconds,
                loop=m_cfg.loop,
                volume=m_cfg.volume,
                fade_in_seconds=m_cfg.fade_in_seconds,
                fade_out_seconds=m_cfg.fade_out_seconds,
                ducking_enabled=m_cfg.ducking_enabled,
                duck_threshold=m_cfg.duck_threshold,
                duck_ratio=m_cfg.duck_ratio,
            )

        if not narration_clips and music_clip is None and not sfx_clips:
            raise AudioError("Audio timeline has no narration, music, or SFX clips.")

        return AudioTimelinePlan(
            project_id=project_id,
            total_duration_seconds=total_duration,
            narration_end_seconds=narration_end,
            narration_clips=narration_clips,
            music_clip=music_clip,
            sfx_clips=sfx_clips,
        )
