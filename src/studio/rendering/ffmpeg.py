"""Safe FFmpeg subprocess encoding, scene transitions, and MP4 composition."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from studio.rendering.timeline import CROSSFADE_TRANSITIONS, PlannedScene
from studio.schemas import TransitionType

XFADE_NAMES: dict[TransitionType, str] = {
    TransitionType.CROSSFADE: "fade",
    TransitionType.SLIDE_LEFT: "slideleft",
    TransitionType.SLIDE_UP: "slideup",
    TransitionType.ZOOM: "zoomin",
}


class FFmpegError(Exception):
    """Raised when FFmpeg is unavailable or fails during encoding/composition."""


class FFmpegComposer:
    """Encodes incremental PNG scene frames and assembles final MP4 videos."""

    def __init__(self, *, ffmpeg_bin: str | None = None) -> None:
        self.ffmpeg_bin = ffmpeg_bin or shutil.which("ffmpeg")

    def _require_ffmpeg(self) -> str:
        if not self.ffmpeg_bin:
            raise FFmpegError("FFmpeg executable not found on PATH.")
        return self.ffmpeg_bin

    def _run(self, args: list[str], *, context: str) -> None:
        ffmpeg = self._require_ffmpeg()
        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *args]
        proc = subprocess.run(
            cmd,
            shell=False,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if proc.returncode != 0:
            raise FFmpegError(
                f"FFmpeg failed during {context} (exit={proc.returncode}): "
                f"{proc.stderr.strip() or proc.stdout.strip()}"
            )

    def encode_scene_frames(
        self,
        *,
        frames_dir: Path,
        planned: PlannedScene,
        output_clip: Path,
    ) -> Path:
        """Encode numbered PNG frames for a single scene to H.264 yuv420p MP4."""
        output_clip.parent.mkdir(parents=True, exist_ok=True)
        temp_clip = output_clip.with_suffix(".tmp.mp4")
        pattern = str((frames_dir / "frame_%06d.png").resolve())

        vf_parts: list[str] = [f"scale={planned.width}:{planned.height}:flags=lanczos"]
        scene = planned.scene
        total_clip_duration = (planned.frame_count + planned.extra_tail_frames) / planned.fps

        if scene.transition_in.type == TransitionType.FADE and scene.transition_in.duration > 0:
            vf_parts.append(f"fade=t=in:st=0:d={scene.transition_in.duration:.4f}")
        if scene.transition_out.type == TransitionType.FADE and scene.transition_out.duration > 0:
            fade_start = max(0.0, planned.duration_seconds - scene.transition_out.duration)
            vf_parts.append(f"fade=t=out:st={fade_start:.4f}:d={scene.transition_out.duration:.4f}")

        vf_parts.append("format=yuv420p")
        vf_filter = ",".join(vf_parts)

        args = [
            "-framerate",
            str(planned.fps),
            "-i",
            pattern,
            "-vf",
            vf_filter,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(planned.fps),
            "-t",
            f"{total_clip_duration:.6f}",
            str(temp_clip),
        ]
        self._run(args, context=f"scene '{scene.scene_id}' encoding")
        temp_clip.replace(output_clip)
        return output_clip

    @staticmethod
    def _resolve_boundary_transition(
        outgoing: PlannedScene,
        incoming: PlannedScene,
    ) -> TransitionType:
        if outgoing.scene.transition_out.type in CROSSFADE_TRANSITIONS:
            return outgoing.scene.transition_out.type
        if incoming.scene.transition_in.type in CROSSFADE_TRANSITIONS:
            return incoming.scene.transition_in.type
        return TransitionType.NONE

    def compose_clips(
        self,
        *,
        planned_scenes: tuple[PlannedScene, ...],
        scene_clips: list[Path],
        output_path: Path,
        fps: int,
    ) -> Path:
        """Assemble encoded scene clips into one MP4 with transitions."""
        if not scene_clips or len(scene_clips) != len(planned_scenes):
            raise FFmpegError("Mismatch between planned scenes and encoded scene clips.")

        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_out = output_path.with_suffix(".tmp.mp4")

        if len(scene_clips) == 1:
            self._run(
                [
                    "-i",
                    str(scene_clips[0]),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "20",
                    "-pix_fmt",
                    "yuv420p",
                    "-r",
                    str(fps),
                    "-movflags",
                    "+faststart",
                    str(temp_out),
                ],
                context="single-scene final remux",
            )
            temp_out.replace(output_path)
            return output_path

        has_xfade = any(scene.overlap_out_seconds > 0 for scene in planned_scenes[:-1])
        if not has_xfade:
            concat_list = output_path.parent / f".{output_path.stem}_concat.txt"
            lines = [f"file '{clip.resolve().as_posix()}'" for clip in scene_clips]
            concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")
            try:
                self._run(
                    [
                        "-f",
                        "concat",
                        "-safe",
                        "0",
                        "-i",
                        str(concat_list),
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-crf",
                        "20",
                        "-pix_fmt",
                        "yuv420p",
                        "-r",
                        str(fps),
                        "-movflags",
                        "+faststart",
                        str(temp_out),
                    ],
                    context="concat composition",
                )
            finally:
                if concat_list.exists():
                    concat_list.unlink()
            temp_out.replace(output_path)
            return output_path

        # Mixed or pure crossfade/slide/zoom transition graph
        input_args: list[str] = []
        for clip in scene_clips:
            input_args.extend(["-i", str(clip)])

        filter_steps: list[str] = []
        current_label = "[0:v]"
        current_duration = (
            planned_scenes[0].duration_seconds
            + planned_scenes[0].extra_tail_frames / planned_scenes[0].fps
        )

        for idx in range(1, len(planned_scenes)):
            prev_scene = planned_scenes[idx - 1]
            curr_scene = planned_scenes[idx]
            out_label = "[vout]" if idx == len(planned_scenes) - 1 else f"[v{idx}]"
            overlap = prev_scene.extra_tail_frames / prev_scene.fps

            if overlap > 0:
                t_type = self._resolve_boundary_transition(prev_scene, curr_scene)
                xfade_name = XFADE_NAMES.get(t_type, "fade")
                offset = max(0.0, current_duration - overlap)
                filter_steps.append(
                    f"{current_label}[{idx}:v]xfade=transition={xfade_name}"
                    f":duration={overlap:.4f}:offset={offset:.4f}{out_label}"
                )
                curr_clip_dur = (
                    curr_scene.duration_seconds
                    + curr_scene.extra_tail_frames / curr_scene.fps
                )
                current_duration = offset + curr_clip_dur
            else:
                filter_steps.append(
                    f"{current_label}[{idx}:v]concat=n=2:v=1:a=0{out_label}"
                )
                curr_clip_dur = (
                    curr_scene.duration_seconds
                    + curr_scene.extra_tail_frames / curr_scene.fps
                )
                current_duration += curr_clip_dur

            current_label = out_label

        filter_complex = ";".join(filter_steps)
        self._run(
            [
                *input_args,
                "-filter_complex",
                filter_complex,
                "-map",
                "[vout]",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-r",
                str(fps),
                "-movflags",
                "+faststart",
                str(temp_out),
            ],
            context="xfade composition",
        )
        temp_out.replace(output_path)
        return output_path

    def mux_audio_video(
        self,
        *,
        video_path: Path,
        audio_path: Path,
        output_path: Path,
    ) -> Path:
        """Mux a video stream (stream-copied without re-encoding) with an audio track."""
        from studio.audio.base import AudioDurationMismatchError
        from studio.audio.providers.base import probe_audio_file
        from studio.quality.auditor import probe_video

        if not video_path.is_file():
            raise FFmpegError(f"Video file not found for muxing: {video_path}")
        if not audio_path.is_file():
            raise FFmpegError(f"Audio file not found for muxing: {audio_path}")

        v_info = probe_video(video_path)
        a_info = probe_audio_file(audio_path)
        if a_info.duration_seconds > v_info.duration_seconds + 0.35:
            raise AudioDurationMismatchError(
                f"Audio duration ({a_info.duration_seconds:.2f}s) exceeds video duration "
                f"({v_info.duration_seconds:.2f}s); refusing to silently cut off audio."
            )

        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_out = output_path.with_suffix(".mux.tmp.mp4")
        if temp_out.exists():
            temp_out.unlink()

        try:
            self._run(
                [
                    "-i",
                    str(video_path),
                    "-i",
                    str(audio_path),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-shortest",
                    "-movflags",
                    "+faststart",
                    str(temp_out),
                ],
                context="audiovisual mux",
            )
            temp_out.replace(output_path)
        finally:
            if temp_out.exists():
                temp_out.unlink()
        return output_path
