"""Deterministic CPU-friendly FFprobe/FFmpeg/Pillow video inspector for reference videos."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageStat

from studio.intelligence.research.evidence import sanitize_untrusted_text
from studio.publishing.approvals import compute_sha256
from studio.quality import VideoProbeError, VideoProbeInfo, probe_video
from studio.references.models import MeasuredVideoFacts, SampledFrameMetric

SUPPORTED_VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
)


class ReferenceInspectionError(Exception):
    """Base error for reference video inspection."""


class UnsupportedReferenceFormatError(ReferenceInspectionError):
    """Raised when a local reference file has an unsupported video format or invalid stream."""


def ensure_confined_path(root_dir: Path, candidate: Path) -> Path:
    """Verify `candidate` resolves strictly inside `root_dir`."""
    resolved_root = root_dir.resolve()
    resolved_target = candidate.resolve()
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise ReferenceInspectionError(
            f"Reference path escapes allowed workspace '{resolved_root}': {candidate}"
        ) from exc
    return resolved_target


def _dominant_hex(img: Image.Image) -> str:
    thumb = img.convert("RGB").resize((24, 24))
    quantized = thumb.quantize(colors=4, method=Image.Quantize.MEDIANCUT)
    palette = quantized.getpalette() or []
    counts = sorted(quantized.getcolors() or [], reverse=True)
    if counts and palette:
        idx = counts[0][1]
        base = idx * 3
        if base + 2 < len(palette):
            r, g, b = palette[base], palette[base + 1], palette[base + 2]
            return f"#{r:02X}{g:02X}{b:02X}"
    stat = ImageStat.Stat(thumb)
    r, g, b = (int(v) for v in stat.mean[:3])
    return f"#{r:02X}{g:02X}{b:02X}"


def _build_contact_sheet(
    frame_paths: list[tuple[float, Path]],
    output_path: Path,
) -> Path | None:
    if not frame_paths:
        return None
    cols = min(3, len(frame_paths))
    rows = (len(frame_paths) + cols - 1) // cols
    cell_w, cell_h = 270, 480
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (12, 16, 28))
    draw = ImageDraw.Draw(sheet)

    for idx, (ts, fpath) in enumerate(frame_paths):
        r = idx // cols
        c = idx % cols
        x0, y0 = c * cell_w, r * cell_h
        with Image.open(fpath) as im:
            rgb = im.convert("RGB")
            rgb.thumbnail((cell_w - 8, cell_h - 32))
            ox = x0 + (cell_w - rgb.width) // 2
            oy = y0 + 6
            sheet.paste(rgb, (ox, oy))
        draw.rectangle([x0 + 4, y0 + cell_h - 24, x0 + cell_w - 4, y0 + cell_h - 4], fill=(20, 26, 42))
        draw.text((x0 + 10, y0 + cell_h - 20), f"t={ts:.2f}s", fill=(230, 238, 250))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path, format="PNG")
    return output_path


def _detect_scene_changes(
    *,
    video_path: Path,
    ffmpeg_bin: str,
    threshold: float = 0.28,
) -> list[float]:
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-i",
            str(video_path),
            "-vf",
            f"select='gt(scene,{threshold:.2f})',showinfo",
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
        return []
    timestamps: list[float] = []
    for match in re.finditer(r"pts_time:([0-9]+(?:\.[0-9]+)?)", proc.stderr):
        val = round(float(match.group(1)), 3)
        if not timestamps or abs(val - timestamps[-1]) >= 0.15:
            timestamps.append(val)
    return timestamps


class LocalVideoInspector:
    """Inspects local reference video streams, samples frames, and extracts visual metrics."""

    def __init__(self, *, references_dir: Path) -> None:
        self.references_dir = references_dir.resolve()

    @staticmethod
    def validate_video_file(video_path: Path) -> VideoProbeInfo:
        """Check file existence, extension allowlist, and FFprobe stream readability."""
        if not video_path.is_file():
            raise ReferenceInspectionError(f"Reference video file not found: {video_path}")
        if video_path.suffix.lower() not in SUPPORTED_VIDEO_EXTENSIONS:
            raise UnsupportedReferenceFormatError(
                f"Unsupported video format '{video_path.suffix}'. "
                f"Supported: {', '.join(sorted(SUPPORTED_VIDEO_EXTENSIONS))}."
            )
        try:
            return probe_video(video_path)
        except VideoProbeError as exc:
            raise UnsupportedReferenceFormatError(
                f"Failed to probe video '{video_path}': {exc}"
            ) from exc

    def inspect(
        self,
        *,
        reference_id: str,
        video_path: Path,
        max_frames: int = 6,
        extract_audio: bool = False,
        transcript_source: Path | None = None,
    ) -> MeasuredVideoFacts:
        """Run bounded FFprobe + FFmpeg frame sampling, contact sheet, and Pillow metrics."""
        ensure_confined_path(self.references_dir, video_path)
        probe = self.validate_video_file(video_path)

        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            raise ReferenceInspectionError("ffmpeg executable not found on PATH.")

        streams = probe.raw.get("streams", [])
        audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
        has_audio = len(audio_streams) > 0
        audio_codec = str(audio_streams[0].get("codec_name")) if has_audio else None

        clamped_frames = max(1, min(24, int(max_frames)))
        frames_dir = ensure_confined_path(
            self.references_dir,
            self.references_dir / "extracted_frames" / reference_id,
        )
        frames_dir.mkdir(parents=True, exist_ok=True)

        duration = max(0.2, probe.duration_seconds)
        sample_count = min(clamped_frames, max(2, int(duration * 2))) if duration >= 0.5 else 1
        step = duration / (sample_count + 1)
        timestamps = [round(step * (i + 1), 3) for i in range(sample_count)]

        sampled_metrics: list[SampledFrameMetric] = []
        sampled_paths: list[tuple[float, Path]] = []
        prev_gray: Image.Image | None = None
        deltas: list[float] = []

        for idx, ts in enumerate(timestamps, start=1):
            out_frame = frames_dir / f"frame_{idx:02d}.jpg"
            proc = subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-ss",
                    f"{ts:.3f}",
                    "-i",
                    str(video_path),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "2",
                    str(out_frame),
                ],
                shell=False,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if proc.returncode != 0 or not out_frame.is_file():
                continue

            with Image.open(out_frame) as im:
                gray = im.convert("L")
                mean_lum = round(float(ImageStat.Stat(gray).mean[0]), 2)
                dom_hex = _dominant_hex(im)
                diff_prev: float | None = None
                if prev_gray is not None:
                    diff_img = ImageChops.difference(gray.resize((96, 96)), prev_gray.resize((96, 96)))
                    diff_prev = round(float(ImageStat.Stat(diff_img).mean[0]), 2)
                    deltas.append(diff_prev)
                prev_gray = gray.copy()

            rel_frame = str(out_frame.relative_to(self.references_dir))
            sampled_paths.append((ts, out_frame))
            sampled_metrics.append(
                SampledFrameMetric(
                    timestamp_seconds=ts,
                    relative_path=rel_frame,
                    mean_luminance=mean_lum,
                    dominant_hex=dom_hex,
                    diff_from_prev=diff_prev,
                )
            )

        contact_path = _build_contact_sheet(sampled_paths, frames_dir / "contact_sheet.png")
        scene_changes = _detect_scene_changes(video_path=video_path, ffmpeg_bin=ffmpeg_bin)

        extracted_audio_rel: str | None = None
        if extract_audio and has_audio:
            transcripts_dir = ensure_confined_path(
                self.references_dir,
                self.references_dir / "transcripts",
            )
            transcripts_dir.mkdir(parents=True, exist_ok=True)
            wav_path = transcripts_dir / f"{reference_id}_audio.wav"
            a_proc = subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-i",
                    str(video_path),
                    "-vn",
                    "-acodec",
                    "pcm_s16le",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    str(wav_path),
                ],
                shell=False,
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )
            if a_proc.returncode == 0 and wav_path.is_file():
                extracted_audio_rel = str(wav_path.relative_to(self.references_dir))

        transcript_rel: str | None = None
        if transcript_source is not None:
            resolved_tr = transcript_source.expanduser().resolve()
            if resolved_tr.is_file():
                raw_tr = resolved_tr.read_text(encoding="utf-8", errors="replace")
                cleaned = sanitize_untrusted_text(raw_tr, max_len=20000)
                transcripts_dir = ensure_confined_path(
                    self.references_dir,
                    self.references_dir / "transcripts",
                )
                transcripts_dir.mkdir(parents=True, exist_ok=True)
                tr_dest = transcripts_dir / f"{reference_id}_transcript.txt"
                tr_dest.write_text(cleaned + "\n", encoding="utf-8")
                transcript_rel = str(tr_dest.relative_to(self.references_dir))

        variation_score = round(sum(deltas) / len(deltas), 2) if deltas else 0.0
        return MeasuredVideoFacts(
            width=probe.width,
            height=probe.height,
            fps=round(probe.fps, 3),
            duration_seconds=round(probe.duration_seconds, 3),
            codec_name=probe.codec_name,
            pix_fmt=probe.pix_fmt,
            has_audio=has_audio,
            audio_codec=audio_codec,
            file_size_bytes=probe.size_bytes,
            sha256=compute_sha256(video_path),
            sampled_frames=sampled_metrics,
            scene_change_timestamps=scene_changes,
            contact_sheet_path=(
                str(contact_path.relative_to(self.references_dir)) if contact_path else None
            ),
            extracted_audio_path=extracted_audio_rel,
            transcript_path=transcript_rel,
            visual_variation_score=variation_score,
        )
