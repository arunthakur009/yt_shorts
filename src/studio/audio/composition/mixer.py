"""Safe FFmpeg audio mixer writing atomic 48 kHz stereo PCM WAV intermediates."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from studio.audio.base import AudioMixError
from studio.audio.composition.filters import build_audio_filter_graph
from studio.audio.models import AudioMixSpec, AudioTimelinePlan
from studio.audio.providers.base import AudioStreamInfo, probe_audio_file
from studio.publishing.approvals import compute_sha256


class FFmpegAudioMixer:
    """Renders an AudioTimelinePlan + AudioMixSpec into an atomic 48 kHz stereo WAV."""

    def __init__(self, *, ffmpeg_bin: str | None = None) -> None:
        self.ffmpeg_bin = ffmpeg_bin or shutil.which("ffmpeg")

    def mix(
        self,
        *,
        project_dir: Path,
        plan: AudioTimelinePlan,
        mix_spec: AudioMixSpec,
        output_path: Path,
        overwrite: bool = False,
    ) -> tuple[Path, AudioStreamInfo, str]:
        """Mix narration, music, and SFX into `output_path` atomically."""
        if not self.ffmpeg_bin:
            raise AudioMixError("FFmpeg executable not found on PATH.")
        if output_path.exists() and not overwrite:
            raise AudioMixError(
                f"Mixed audio output already exists: {output_path}. Pass overwrite=True or --overwrite."
            )

        inputs, filter_complex = build_audio_filter_graph(plan=plan, mix_spec=mix_spec)
        cmd: list[str] = [self.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
        for rel_path, loop in inputs:
            abs_file = (project_dir / rel_path).resolve()
            if not abs_file.is_file():
                raise AudioMixError(f"Audio mix input file missing: {abs_file}")
            if loop:
                cmd.extend(["-stream_loop", "-1"])
            cmd.extend(["-i", str(abs_file)])

        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_wav = output_path.with_suffix(".tmp.wav")
        if temp_wav.exists():
            temp_wav.unlink()

        cmd.extend(
            [
                "-filter_complex",
                filter_complex,
                "-map",
                "[out]",
                "-ar",
                str(mix_spec.sample_rate),
                "-ac",
                str(mix_spec.channels),
                "-c:a",
                "pcm_s16le",
                str(temp_wav),
            ]
        )

        try:
            proc = subprocess.run(
                cmd,
                shell=False,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            if proc.returncode != 0:
                raise AudioMixError(
                    f"FFmpeg audio mix failed (exit={proc.returncode}): "
                    f"{proc.stderr.strip() or proc.stdout.strip()}"
                )
            if not temp_wav.is_file() or temp_wav.stat().st_size == 0:
                raise AudioMixError("FFmpeg audio mix produced an empty WAV file.")
            temp_wav.replace(output_path)
        finally:
            if temp_wav.exists():
                temp_wav.unlink()

        info = probe_audio_file(output_path)
        checksum = compute_sha256(output_path)
        return output_path, info, checksum
