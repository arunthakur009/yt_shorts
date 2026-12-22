"""Technical audio quality auditor using FFprobe, volumedetect, silencedetect, and ebur128."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from studio.audio.base import AUDIO_CHANNELS, AUDIO_SAMPLE_RATE
from studio.audio.models import AudioQualityReport
from studio.audio.providers.base import AudioStreamInfo, probe_audio_file
from studio.publishing.approvals import compute_sha256
from studio.schemas import QualityCheckItem, utc_now


class AudioQualityAuditor:
    """Validates stream metadata, loudness, clipping, and unintended silence."""

    def __init__(
        self,
        *,
        ffmpeg_bin: str | None = None,
        ffprobe_bin: str | None = None,
    ) -> None:
        self.ffmpeg_bin = ffmpeg_bin or shutil.which("ffmpeg")
        self.ffprobe_bin = ffprobe_bin or shutil.which("ffprobe")

    def _analyze_loudness_and_peaks(
        self,
        audio_path: Path,
    ) -> tuple[float | None, float | None, list[float], str | None]:
        """Run FFmpeg volumedetect, silencedetect, and ebur128 in a single pass."""
        if not self.ffmpeg_bin:
            return None, None, [], "ffmpeg unavailable; signal analysis skipped."

        proc = subprocess.run(
            [
                self.ffmpeg_bin,
                "-hide_banner",
                "-i",
                str(audio_path),
                "-af",
                "volumedetect,silencedetect=n=-50dB:d=2.5,ebur128=framelog=quiet",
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
            return None, None, [], f"ffmpeg audio analysis failed: {proc.stderr.strip()}"

        stderr = proc.stderr
        max_vol: float | None = None
        m_vol = re.search(r"max_volume:\s*(-?[0-9.]+)\s*dB", stderr)
        if m_vol:
            max_vol = float(m_vol.group(1))

        # Parse final Summary I: <val> LUFS from ebur128
        lufs: float | None = None
        m_lufs = re.findall(r"\bI:\s*(-?[0-9.]+)\s*LUFS", stderr)
        if m_lufs:
            lufs = float(m_lufs[-1])

        silence_durations = [
            float(val)
            for val in re.findall(r"silence_duration:\s*([0-9.]+)", stderr)
        ]
        return lufs, max_vol, silence_durations, None

    def audit(
        self,
        *,
        project_id: str,
        project_dir: Path,
        audio_path: Path,
        expected_duration_seconds: float | None = None,
        expected_sample_rate: int = AUDIO_SAMPLE_RATE,
        expected_channels: int = AUDIO_CHANNELS,
        duration_tolerance_seconds: float = 0.35,
        min_lufs: float = -30.0,
        max_lufs: float = -8.0,
        max_peak_db: float = -0.1,
    ) -> AudioQualityReport:
        """Perform technical QA assertions on `audio_path`."""
        checks: list[QualityCheckItem] = []
        rel_audio = (
            str(audio_path.relative_to(project_dir))
            if audio_path.is_relative_to(project_dir)
            else str(audio_path)
        )

        exists_ok = audio_path.is_file() and audio_path.stat().st_size > 0
        checks.append(
            QualityCheckItem(
                name="file_exists_non_empty",
                passed=exists_ok,
                details=(
                    f"size={audio_path.stat().st_size} bytes"
                    if exists_ok
                    else f"Missing or empty audio file: {audio_path}"
                ),
            )
        )
        if not exists_ok:
            return AudioQualityReport(
                project_id=project_id,
                audio_path=rel_audio,
                audio_checksum="0" * 64,
                checked_at=utc_now(),
                passed=False,
                checks=checks,
                summary="Audio QA failed: file is missing or empty.",
            )

        checksum = compute_sha256(audio_path)
        info: AudioStreamInfo | None = None
        try:
            info = probe_audio_file(audio_path, ffprobe_bin=self.ffprobe_bin)
            checks.append(
                QualityCheckItem(
                    name="ffprobe_audio_stream",
                    passed=True,
                    details=(
                        f"codec={info.codec_name}, sample_rate={info.sample_rate}, "
                        f"channels={info.channels}, duration={info.duration_seconds:.3f}s"
                    ),
                )
            )
        except Exception as exc:
            checks.append(
                QualityCheckItem(
                    name="ffprobe_audio_stream",
                    passed=False,
                    details=str(exc),
                )
            )
            return AudioQualityReport(
                project_id=project_id,
                audio_path=rel_audio,
                audio_checksum=checksum,
                checked_at=utc_now(),
                passed=False,
                checks=checks,
                summary=f"Audio QA failed: {exc}",
            )

        sr_ok = info.sample_rate == expected_sample_rate
        checks.append(
            QualityCheckItem(
                name="sample_rate_matches",
                passed=sr_ok,
                details=f"actual={info.sample_rate}Hz, expected={expected_sample_rate}Hz",
            )
        )

        ch_ok = info.channels == expected_channels
        checks.append(
            QualityCheckItem(
                name="channel_count_matches",
                passed=ch_ok,
                details=f"actual={info.channels}, expected={expected_channels}",
            )
        )

        if expected_duration_seconds is not None:
            diff = abs(info.duration_seconds - expected_duration_seconds)
            dur_ok = diff <= duration_tolerance_seconds
            checks.append(
                QualityCheckItem(
                    name="duration_matches_timeline",
                    passed=dur_ok,
                    details=(
                        f"actual={info.duration_seconds:.3f}s, "
                        f"expected={expected_duration_seconds:.3f}s, diff={diff:.3f}s"
                    ),
                )
            )

        lufs, max_vol, silences, err_msg = self._analyze_loudness_and_peaks(audio_path)
        if err_msg is not None:
            checks.append(
                QualityCheckItem(name="signal_analysis", passed=False, details=err_msg)
            )
        else:
            clip_ok = max_vol is not None and max_vol <= max_peak_db and max_vol > -70.0
            checks.append(
                QualityCheckItem(
                    name="no_clipping_or_dead_audio",
                    passed=clip_ok,
                    details=f"max_volume={max_vol} dB (threshold <= {max_peak_db} dB)",
                )
            )

            silence_ok = not any(s >= 2.5 for s in silences)
            checks.append(
                QualityCheckItem(
                    name="no_unintended_long_silence",
                    passed=silence_ok,
                    details=(
                        "No silent intervals >= 2.5s"
                        if silence_ok
                        else f"Detected long silence intervals: {silences}"
                    ),
                )
            )

            lufs_ok = lufs is not None and (min_lufs <= lufs <= max_lufs)
            checks.append(
                QualityCheckItem(
                    name="loudness_within_target",
                    passed=lufs_ok,
                    details=f"integrated={lufs} LUFS (target {min_lufs}..{max_lufs} LUFS)",
                )
            )

        all_passed = all(c.passed for c in checks)
        failed = [c.name for c in checks if not c.passed]
        summary = (
            "All technical audio checks passed (stream, sample rate, channels, duration, peaks, loudness)."
            if all_passed
            else f"Technical audio QA failed: {', '.join(failed)}."
        )
        return AudioQualityReport(
            project_id=project_id,
            audio_path=rel_audio,
            audio_checksum=checksum,
            checked_at=utc_now(),
            passed=all_passed,
            sample_rate=info.sample_rate,
            channels=info.channels,
            duration_seconds=info.duration_seconds,
            integrated_lufs=lufs,
            max_volume_db=max_vol,
            checks=checks,
            summary=summary,
        )
