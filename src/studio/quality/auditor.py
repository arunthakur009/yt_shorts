"""FFprobe and frame-level technical quality auditor for rendered Shorts."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageStat

from studio.publishing.approvals import compute_sha256
from studio.quality.base import QualityAuditRequest
from studio.schemas import QualityCheckItem, QualityReport, utc_now


@dataclass(frozen=True)
class VideoProbeInfo:
    """Structured video stream metadata extracted via ffprobe."""

    width: int
    height: int
    fps: float
    duration_seconds: float
    codec_name: str
    pix_fmt: str
    nb_frames: int | None
    size_bytes: int
    raw: dict[str, Any]


class VideoProbeError(Exception):
    """Raised when ffprobe fails or cannot locate a video stream."""


def parse_ffprobe_rate(rate_str: str) -> float:
    """Parse FFprobe rational frame rate strings like '30/1' or '30000/1001'."""
    if "/" in rate_str:
        num_s, den_s = rate_str.split("/", 1)
        num = float(num_s)
        den = float(den_s)
        return num / den if den > 0 else 0.0
    return float(rate_str)


def probe_video(video_path: Path, *, ffprobe_bin: str | None = None) -> VideoProbeInfo:
    """Inspect a video file with ffprobe and return structured stream info."""
    resolved_ffprobe = ffprobe_bin or shutil.which("ffprobe")
    if not resolved_ffprobe:
        raise VideoProbeError("ffprobe executable not found on PATH.")
    if not video_path.is_file():
        raise VideoProbeError(f"Video file not found: {video_path}")

    proc = subprocess.run(
        [
            resolved_ffprobe,
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(video_path),
        ],
        shell=False,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise VideoProbeError(
            f"ffprobe failed (exit={proc.returncode}): {proc.stderr.strip()}"
        )

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise VideoProbeError(f"ffprobe returned invalid JSON: {exc}") from exc

    streams = payload.get("streams", [])
    video_stream = next(
        (s for s in streams if s.get("codec_type") == "video"),
        None,
    )
    if video_stream is None:
        raise VideoProbeError("No video stream found in container.")

    fmt = payload.get("format", {})
    duration_raw = video_stream.get("duration") or fmt.get("duration") or "0"
    rate_raw = video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "0/1"
    nb_frames_raw = video_stream.get("nb_frames")

    return VideoProbeInfo(
        width=int(video_stream.get("width", 0)),
        height=int(video_stream.get("height", 0)),
        fps=parse_ffprobe_rate(str(rate_raw)),
        duration_seconds=float(duration_raw),
        codec_name=str(video_stream.get("codec_name", "")),
        pix_fmt=str(video_stream.get("pix_fmt", "")),
        nb_frames=int(nb_frames_raw) if nb_frames_raw is not None else None,
        size_bytes=video_path.stat().st_size,
        raw=payload,
    )


class VideoQualityAuditor:
    """Implements QualityAuditor using FFprobe, FFmpeg blackdetect, and frame variance."""

    def __init__(
        self,
        *,
        ffprobe_bin: str | None = None,
        ffmpeg_bin: str | None = None,
    ) -> None:
        self.ffprobe_bin = ffprobe_bin or shutil.which("ffprobe")
        self.ffmpeg_bin = ffmpeg_bin or shutil.which("ffmpeg")

    def _detect_black_segments(self, video_path: Path) -> tuple[bool, str]:
        """Run FFmpeg blackdetect and sample mid-frame variance."""
        if not self.ffmpeg_bin:
            return True, "ffmpeg unavailable; black-frame scan skipped."

        proc = subprocess.run(
            [
                self.ffmpeg_bin,
                "-hide_banner",
                "-i",
                str(video_path),
                "-vf",
                "blackdetect=d=0.4:pic_th=0.98:pix_th=0.10",
                "-an",
                "-f",
                "null",
                "-",
            ],
            shell=False,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            return False, f"blackdetect failed: {proc.stderr.strip()}"

        black_matches = re.findall(
            r"black_start:([0-9.]+)\s+black_end:([0-9.]+)\s+black_duration:([0-9.]+)",
            proc.stderr,
        )
        if black_matches:
            intervals = ", ".join(
                f"{start}s-{end}s ({dur}s)" for start, end, dur in black_matches
            )
            return False, f"Detected sustained black intervals: {intervals}"

        # Sample a representative frame to ensure frames are not completely uniform/empty
        with tempfile.TemporaryDirectory() as tmp_dir:
            sample_png = Path(tmp_dir) / "sample.png"
            sample_proc = subprocess.run(
                [
                    self.ffmpeg_bin,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    "0.2",
                    "-i",
                    str(video_path),
                    "-vframes",
                    "1",
                    str(sample_png),
                ],
                shell=False,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if sample_proc.returncode == 0 and sample_png.is_file():
                with Image.open(sample_png) as img:
                    stddev = sum(ImageStat.Stat(img.convert("RGB")).stddev) / 3.0
                if stddev < 1.0:
                    return False, f"Sampled frame appears visually empty (stddev={stddev:.2f})."
                return True, f"No sustained black intervals; sample frame stddev={stddev:.2f}."

        return True, "No sustained black intervals detected."

    def audit(self, request: QualityAuditRequest) -> QualityReport:
        """Run technical QA checks against a rendered MP4 and return a QualityReport."""
        checks: list[QualityCheckItem] = []
        video_path = request.video_path
        rel_video = (
            str(video_path.relative_to(request.project_dir))
            if video_path.is_relative_to(request.project_dir)
            else str(video_path)
        )

        # 1. File exists and non-empty
        exists_ok = video_path.is_file() and video_path.stat().st_size > 0
        checks.append(
            QualityCheckItem(
                name="file_exists_non_empty",
                passed=exists_ok,
                details=(
                    f"size={video_path.stat().st_size} bytes"
                    if exists_ok
                    else f"Missing or empty video file: {video_path}"
                ),
            )
        )
        if not exists_ok:
            return QualityReport(
                project_id=request.project_id,
                video_path=rel_video,
                video_checksum="0" * 64,
                checked_at=utc_now(),
                passed=False,
                checks=checks,
                summary="QA failed: rendered video file is missing or empty.",
            )

        checksum = compute_sha256(video_path)

        # 2 & 3. FFprobe inspectable & video stream exists
        probe: VideoProbeInfo | None = None
        try:
            probe = probe_video(video_path, ffprobe_bin=self.ffprobe_bin)
            checks.append(
                QualityCheckItem(
                    name="ffprobe_video_stream",
                    passed=True,
                    details=(
                        f"{probe.width}x{probe.height} @ {probe.fps:.2f}fps, "
                        f"codec={probe.codec_name}, pix_fmt={probe.pix_fmt}, "
                        f"duration={probe.duration_seconds:.3f}s"
                    ),
                )
            )
        except VideoProbeError as exc:
            checks.append(
                QualityCheckItem(
                    name="ffprobe_video_stream",
                    passed=False,
                    details=str(exc),
                )
            )
            return QualityReport(
                project_id=request.project_id,
                video_path=rel_video,
                video_checksum=checksum,
                checked_at=utc_now(),
                passed=False,
                checks=checks,
                summary=f"QA failed: {exc}",
            )

        # 4. Resolution matches
        exp_w = request.expected_width or request.config.video.width
        exp_h = request.expected_height or request.config.video.height
        res_ok = probe.width == exp_w and probe.height == exp_h
        checks.append(
            QualityCheckItem(
                name="resolution_matches",
                passed=res_ok,
                details=f"actual={probe.width}x{probe.height}, expected={exp_w}x{exp_h}",
            )
        )

        # 5. Frame rate matches
        exp_fps = request.expected_fps or request.config.video.fps
        fps_ok = abs(probe.fps - exp_fps) <= 0.5
        checks.append(
            QualityCheckItem(
                name="fps_matches",
                passed=fps_ok,
                details=f"actual={probe.fps:.2f}, expected={exp_fps}",
            )
        )

        # 6. Duration matches timeline
        exp_dur = (
            request.expected_duration_seconds
            if request.expected_duration_seconds is not None
            else float(request.config.video.target_duration)
        )
        dur_diff = abs(probe.duration_seconds - exp_dur)
        dur_ok = dur_diff <= request.duration_tolerance_seconds
        checks.append(
            QualityCheckItem(
                name="duration_within_tolerance",
                passed=dur_ok,
                details=(
                    f"actual={probe.duration_seconds:.3f}s, expected={exp_dur:.3f}s, "
                    f"diff={dur_diff:.3f}s (tol={request.duration_tolerance_seconds:.2f}s)"
                ),
            )
        )

        # 7. Codec and pixel format
        codec_ok = probe.codec_name == "h264" and probe.pix_fmt == "yuv420p"
        checks.append(
            QualityCheckItem(
                name="codec_and_pixel_format",
                passed=codec_ok,
                details=f"codec={probe.codec_name} (expected h264), pix_fmt={probe.pix_fmt} (expected yuv420p)",
            )
        )

        # 8. Scene outputs non-empty (when provided)
        if request.scene_outputs is not None:
            missing_scenes = [
                sid
                for sid, path in request.scene_outputs.items()
                if not path.is_file() or path.stat().st_size == 0
            ]
            scenes_ok = len(request.scene_outputs) > 0 and len(missing_scenes) == 0
            checks.append(
                QualityCheckItem(
                    name="scene_outputs_present",
                    passed=scenes_ok,
                    details=(
                        f"verified {len(request.scene_outputs)} scene clip(s)"
                        if scenes_ok
                        else f"missing or empty scene clips: {missing_scenes}"
                    ),
                )
            )

        # 9. Black / empty frame detection
        black_ok, black_details = self._detect_black_segments(video_path)
        checks.append(
            QualityCheckItem(
                name="no_unintended_black_or_empty_frames",
                passed=black_ok,
                details=black_details,
            )
        )

        # 10. Audio stream verification when audio is expected
        if request.require_audio:
            audio_stream = next(
                (s for s in probe.raw.get("streams", []) if s.get("codec_type") == "audio"),
                None,
            )
            if audio_stream is None:
                checks.append(
                    QualityCheckItem(
                        name="audio_stream_present",
                        passed=False,
                        details="Expected audio stream in audiovisual MP4, found none.",
                    )
                )
            else:
                a_codec = str(audio_stream.get("codec_name", ""))
                a_sr = int(audio_stream.get("sample_rate", 0))
                a_ch = int(audio_stream.get("channels", 0))
                a_ok = a_codec == "aac" and a_sr == 48000 and a_ch == 2
                checks.append(
                    QualityCheckItem(
                        name="audio_stream_present",
                        passed=a_ok,
                        details=f"codec={a_codec} (expected aac), sample_rate={a_sr}, channels={a_ch}",
                    )
                )

        all_passed = all(item.passed for item in checks)
        failed_names = [item.name for item in checks if not item.passed]
        summary = (
            "All technical render checks passed (metadata, stream, codec, duration, black-frame scan)."
            if all_passed
            else f"Technical QA failed checks: {', '.join(failed_names)}."
        )
        return QualityReport(
            project_id=request.project_id,
            video_path=rel_video,
            video_checksum=checksum,
            checked_at=utc_now(),
            passed=all_passed,
            checks=checks,
            summary=summary,
        )
