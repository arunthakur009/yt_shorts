"""Mandatory real integration tests (Tests A, B, C, and D) for audio production."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageStat
from typer.testing import CliRunner

from studio.audio import (
    FINAL_AUDIO_MIX_FILENAME,
    KokoroTTSProvider,
    NarrationScript,
    NarrationSegment,
    TTSProviderType,
    probe_audio_file,
)
from studio.cli import app
from studio.config import StudioPaths
from studio.project import ProjectEngine
from studio.quality import probe_video
from studio.schemas import (
    BackgroundSpec,
    LifecycleStage,
    SceneSpec,
    SceneType,
    Storyboard,
)

runner = CliRunner()


def _make_wav(path: Path, *, duration: float, freq: int, amp: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate=48000:duration={duration}",
            "-af",
            f"volume={amp}",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        shell=False,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def _prepare_project_at_storyboard(
    engine: ProjectEngine,
    *,
    title: str,
    total_duration: float,
) -> tuple[str, Path]:
    rec, _, _ = engine.create_project(title)
    pdir = rec.project_dir
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.RESEARCH)
    (pdir / "research" / "notes.md").write_text("Atlantic mystery facts.\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.SCRIPT)
    (pdir / "script" / "script.md").write_text("Short narration script.\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.STORYBOARD)

    d = round(total_duration / 3.0, 2)
    d3 = round(total_duration - 2 * d, 2)
    sb = Storyboard(
        project_id=rec.id,
        fps=24,
        total_duration=total_duration,
        scenes=[
            SceneSpec(
                scene_id="scene_01",
                order=1,
                scene_type=SceneType.TITLE_CARD,
                title="Mary Celeste",
                start_time=0.0,
                duration=d,
                visual_spec={"eyebrow": "MYSTERY", "subtitle": "1872 Atlantic"},
            ),
            SceneSpec(
                scene_id="scene_02",
                order=2,
                scene_type=SceneType.TEXT_SCENE,
                title="Discovery",
                start_time=d,
                duration=d,
                visual_spec={"body": "Abandoned adrift with zero crew", "highlights": ["zero", "crew"]},
            ),
            SceneSpec(
                scene_id="scene_03",
                order=3,
                scene_type=SceneType.DIAGRAM_SCENE,
                title="Clues",
                start_time=round(2 * d, 2),
                duration=d3,
                background=BackgroundSpec(kind="grid"),
                visual_spec={"nodes": [{"label": "Cargo Intact"}, {"label": "Crew Missing"}]},
            ),
        ],
    )
    (pdir / "storyboard" / "storyboard.json").write_text(
        sb.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return rec.id, pdir


def test_a_and_c_edge_tts_subtitles_and_complete_audio_mix(
    isolated_paths: StudioPaths,
    tmp_path: Path,
) -> None:
    """Test A (real Edge TTS 2 segments + subtitles) and Test C (real mix with music + 2 SFX + ducking)."""
    engine = ProjectEngine(paths=isolated_paths)
    pid, pdir = _prepare_project_at_storyboard(engine, title="Edge TTS and Mix", total_duration=7.5)
    base_arg = str(isolated_paths.base_dir)

    script_file = tmp_path / "narration.json"
    script = NarrationScript(
        script_id="main_narration",
        language="en-US",
        provider=TTSProviderType.EDGE_TTS,
        voice="en-US-AriaNeural",
        segments=[
            NarrationSegment(
                id="intro",
                scene_id="scene_01",
                text="Something strange happened in the Atlantic.",
                pause_after_ms=250,
            ),
            NarrationSegment(
                id="reveal",
                scene_id="scene_02",
                text="A ship was found completely abandoned.",
                pause_after_ms=250,
            ),
        ],
    )
    script_file.write_text(script.model_dump_json(indent=2), encoding="utf-8")

    # Test A: Generate via CLI
    gen_res = runner.invoke(
        app,
        [
            "audio",
            "generate",
            pid,
            "--script-file",
            str(script_file),
            "--subtitle-mode",
            "word_highlight",
            "--base-dir",
            base_arg,
        ],
    )
    assert gen_res.exit_code == 0, gen_res.output

    manifest, _ = engine.inspect_audio(pid)
    assert len(manifest.narration_segments) == 2
    for seg in manifest.narration_segments:
        seg_path = pdir / seg.audio_path
        assert seg_path.is_file() and seg_path.stat().st_size > 0
        probed = probe_audio_file(seg_path)
        assert abs(probed.duration_seconds - seg.duration_seconds) <= 0.1
        assert len(seg.word_timings) > 0

    srt_text = (pdir / manifest.subtitles["srt"]).read_text(encoding="utf-8")
    vtt_text = (pdir / manifest.subtitles["vtt"]).read_text(encoding="utf-8")
    assert "-->" in srt_text
    assert vtt_text.startswith("WEBVTT")

    # Cache reuse check via second CLI run
    gen_res2 = runner.invoke(
        app,
        ["audio", "generate", pid, "--script-file", str(script_file), "--base-dir", base_arg],
    )
    assert gen_res2.exit_code == 0
    assert "2 reused from cache" in gen_res2.stdout

    # Test C: Complete mix with narration + background music + 2 SFX + fades + ducking
    music_wav = tmp_path / "bg_music.wav"
    sfx1_wav = tmp_path / "sfx_whoosh.wav"
    sfx2_wav = tmp_path / "sfx_chime.wav"
    _make_wav(music_wav, duration=8.0, freq=196, amp=0.22)
    _make_wav(sfx1_wav, duration=0.45, freq=660, amp=0.40)
    _make_wav(sfx2_wav, duration=0.45, freq=880, amp=0.40)

    mix_outcome = engine.mix_audio(
        pid,
        music_file=music_wav,
        music_volume=0.30,
        music_loop=False,
        ducking_enabled=True,
        sfx_configs=[
            (sfx1_wav, 0.1, "scene_01", None),
            (sfx2_wav, 0.1, "scene_02", None),
        ],
        target_duration=7.5,
    )
    assert mix_outcome.qa_report.passed, mix_outcome.qa_report.summary
    mix_info = probe_audio_file(pdir / FINAL_AUDIO_MIX_FILENAME)
    assert mix_info.sample_rate == 48000
    assert mix_info.channels == 2
    assert abs(mix_info.duration_seconds - 7.5) <= 0.35


def test_b_kokoro_local_inference_and_cache(isolated_paths: StudioPaths) -> None:
    """Test B: Real local Kokoro ONNX CPU synthesis + FFprobe + cache reuse."""
    kokoro = KokoroTTSProvider()
    ok, reason = kokoro.health_check()
    if not ok:
        pytest.skip(f"Kokoro models unavailable locally: {reason}")

    voices = kokoro.list_voices("en-us")
    assert len(voices) > 0
    chosen_voice = "af_heart" if any(v.voice_id == "af_heart" for v in voices) else voices[0].voice_id

    engine = ProjectEngine(paths=isolated_paths)
    pid, pdir = _prepare_project_at_storyboard(engine, title="Kokoro Local Test", total_duration=4.5)

    script = NarrationScript(
        script_id="kokoro_narration",
        language="en-US",
        provider=TTSProviderType.KOKORO,
        voice=chosen_voice,
        segments=[
            NarrationSegment(id="k1", scene_id="scene_01", text="Testing local Kokoro audio."),
        ],
    )
    outcome1 = engine.audio_engine.generate_narration(
        project_dir=pdir,
        project_id=pid,
        script=script,
        provider_instance=kokoro,
    )
    assert len(outcome1.segments) == 1
    assert outcome1.segments[0].cached is False
    k_info = probe_audio_file(pdir / outcome1.segments[0].audio_path)
    assert k_info.sample_rate == 24000
    assert k_info.duration_seconds > 0.5

    # Cache reuse on second run
    outcome2 = engine.audio_engine.generate_narration(
        project_dir=pdir,
        project_id=pid,
        script=script,
        provider_instance=kokoro,
    )
    assert outcome2.segments[0].cached is True


def test_d_full_audiovisual_short_both_backends(
    isolated_paths: StudioPaths,
    tmp_path: Path,
) -> None:
    """Test D: Full audiovisual Short rendered through BOTH code_driven and hyperframes with --with-audio."""
    engine = ProjectEngine(paths=isolated_paths)
    pid, pdir = _prepare_project_at_storyboard(engine, title="Audiovisual Dual Backend", total_duration=6.0)
    base_arg = str(isolated_paths.base_dir)

    script_file = tmp_path / "narration.json"
    script = NarrationScript(
        script_id="main_narration",
        language="en-US",
        provider=TTSProviderType.EDGE_TTS,
        voice="en-US-AriaNeural",
        segments=[
            NarrationSegment(id="s1", scene_id="scene_01", text="A ghost ship adrift.", pause_after_ms=200),
            NarrationSegment(id="s2", scene_id="scene_02", text="No crew was ever found."),
        ],
    )
    script_file.write_text(script.model_dump_json(indent=2), encoding="utf-8")

    gen_res = runner.invoke(
        app,
        ["audio", "generate", pid, "--script-file", str(script_file), "--base-dir", base_arg],
    )
    assert gen_res.exit_code == 0, gen_res.output

    music_wav = tmp_path / "music.wav"
    _make_wav(music_wav, duration=6.5, freq=220, amp=0.18)
    mix_res = runner.invoke(
        app,
        ["audio", "mix", pid, "--music", str(music_wav), "--duration", "6.0", "--base-dir", base_arg],
    )
    assert mix_res.exit_code == 0, mix_res.output

    # 1. Render audiovisual Short via code_driven (preview resolution for fast CPU test)
    cd_res = runner.invoke(
        app,
        [
            "render",
            pid,
            "--renderer",
            "code_driven",
            "--preview",
            "--with-audio",
            "--output-version",
            "av_cd",
            "--base-dir",
            base_arg,
        ],
    )
    assert cd_res.exit_code == 0, cd_res.output
    cd_mp4 = pdir / "renders" / "preview_av_cd.mp4"
    assert cd_mp4.is_file()

    # 2. Render audiovisual Short via hyperframes (final 1080x1920 + full lifecycle -> review)
    hf_res = runner.invoke(
        app,
        [
            "render",
            pid,
            "--renderer",
            "hyperframes",
            "--with-audio",
            "--base-dir",
            base_arg,
        ],
    )
    assert hf_res.exit_code == 0, hf_res.output
    hf_mp4 = pdir / "renders" / "final_v1.mp4"
    assert hf_mp4.is_file()
    assert engine.status_project(pid).current_stage == LifecycleStage.REVIEW

    for mp4_path, exp_res in ((cd_mp4, (360, 640)), (hf_mp4, (1080, 1920))):
        v_info = probe_video(mp4_path)
        assert (v_info.width, v_info.height) == exp_res
        assert v_info.codec_name == "h264"
        assert v_info.pix_fmt == "yuv420p"
        assert abs(v_info.duration_seconds - 6.0) <= 0.35

        audio_stream = next(
            (s for s in v_info.raw.get("streams", []) if s.get("codec_type") == "audio"),
            None,
        )
        assert audio_stream is not None
        assert audio_stream["codec_name"] == "aac"
        assert int(audio_stream["sample_rate"]) == 48000
        assert int(audio_stream["channels"]) == 2

        # Verify actual non-silent audio signal via volumedetect
        vol_proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", str(mp4_path), "-af", "volumedetect", "-f", "null", "-"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        m_max = re.search(r"max_volume:\s*(-?[0-9.]+)\s*dB", vol_proc.stderr)
        assert m_max is not None and float(m_max.group(1)) > -40.0

        # Extract representative frame and verify non-blank visual content
        frame_png = tmp_path / f"{mp4_path.stem}_frame.png"
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", "1.0", "-i", str(mp4_path), "-vframes", "1", str(frame_png),
            ],
            shell=False,
            check=True,
        )
        with Image.open(frame_png) as img:
            stddev = sum(ImageStat.Stat(img.convert("RGB")).stddev) / 3.0
            assert stddev > 5.0
