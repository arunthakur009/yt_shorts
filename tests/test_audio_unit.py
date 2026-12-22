"""Unit tests for Stage 3 narration schemas, caching, subtitles, timeline, and approvals."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from studio.audio import (
    AudioAssetError,
    AudioAssetManager,
    AudioDurationMismatchError,
    AudioMixSpec,
    AudioQualityAuditor,
    AudioTimelineBuilder,
    EdgeTTSProvider,
    KokoroTTSProvider,
    MusicTrackConfig,
    NarrationCache,
    NarrationScript,
    NarrationSegment,
    PronunciationOverride,
    SegmentSynthesisResult,
    SFXTrackConfig,
    SubtitleGenerator,
    TTSProvider,
    TTSProviderError,
    TTSProviderType,
    WordTiming,
    compute_segment_cache_key,
    format_srt,
    format_vtt,
)
from studio.project import ProjectEngine
from studio.publishing import ApprovalManager, PublishingPolicy, PublishingRejectedError
from studio.schemas import (
    ApprovalStage,
    SceneSpec,
    Storyboard,
    YouTubeMetadata,
    YouTubeVisibility,
)


def _synth_wav(path: Path, *, duration: float = 1.0, freq: int = 440, amp: float = 0.25) -> None:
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


def test_narration_script_validation_and_storyboard_refs() -> None:
    # Valid script
    script = NarrationScript(
        script_id="main",
        language="en-US",
        provider=TTSProviderType.EDGE_TTS,
        voice="en-US-AriaNeural",
        segments=[
            NarrationSegment(id="seg1", scene_id="s1", text="Hello ocean.", pause_after_ms=250),
            NarrationSegment(id="seg2", scene_id="s2", text="Empty ship."),
        ],
    )
    assert len(script.segments) == 2

    # Duplicate segment IDs rejected
    with pytest.raises(ValidationError, match="Duplicate"):
        NarrationScript(
            language="en-US",
            provider=TTSProviderType.EDGE_TTS,
            voice="en-US-AriaNeural",
            segments=[
                NarrationSegment(id="dup", text="One"),
                NarrationSegment(id="dup", text="Two"),
            ],
        )

    # Blank text or negative pause or invalid language rejected
    with pytest.raises(ValidationError):
        NarrationSegment(id="s1", text="   ")
    with pytest.raises(ValidationError):
        NarrationSegment(id="s1", text="Valid", pause_before_ms=-1)
    with pytest.raises(ValidationError):
        NarrationScript(
            language="not valid!",
            provider=TTSProviderType.EDGE_TTS,
            voice="en-US-AriaNeural",
            segments=[NarrationSegment(id="s1", text="Hello")],
        )

    # Unknown storyboard scene_id rejected
    sb = Storyboard(
        project_id="proj-123",
        total_duration=4.0,
        scenes=[SceneSpec(scene_id="s1", order=1, title="One", start_time=0.0, duration=4.0)],
    )
    with pytest.raises(ValueError, match="unknown storyboard scene_id"):
        script.validate_against_storyboard(sb)


def test_provider_protocols_and_error_handling(tmp_path: Path) -> None:
    assert isinstance(EdgeTTSProvider(), TTSProvider)
    assert isinstance(KokoroTTSProvider(), TTSProvider)

    # Kokoro without model files fails gracefully without downloading
    kokoro = KokoroTTSProvider(cache_dir=tmp_path / "empty_kokoro")
    ok, msg = kokoro.health_check()
    assert not ok
    assert "setup-kokoro" in msg
    with pytest.raises(TTSProviderError, match="setup-kokoro"):
        kokoro.list_voices()

    # Edge TTS network error does NOT silently switch voices
    edge = EdgeTTSProvider()
    with patch("edge_tts.Communicate", side_effect=RuntimeError("TLS timeout")):
        from studio.audio import TTSSegmentRequest

        with pytest.raises(TTSProviderError, match="en-US-AriaNeural"):
            edge.generate_segment(
                TTSSegmentRequest(
                    segment_id="s1",
                    text="Hello",
                    language="en-US",
                    voice="en-US-AriaNeural",
                    output_path=tmp_path / "s1.mp3",
                )
            )


def test_cache_key_reuse_single_segment_regeneration_and_corruption_recovery(
    tmp_path: Path,
) -> None:
    k1 = compute_segment_cache_key(
        text="Hello world",
        provider="edge_tts",
        voice="en-US-AriaNeural",
        language="en-US",
        speed=1.0,
        pitch="+0Hz",
        volume=1.0,
        model_version="v1",
        pronunciations=[],
    )
    k2 = compute_segment_cache_key(
        text="Hello world",
        provider="edge_tts",
        voice="en-US-AriaNeural",
        language="en-US",
        speed=1.1,
        pitch="+0Hz",
        volume=1.0,
        model_version="v1",
        pronunciations=[PronunciationOverride(term="world", replacement="earth")],
    )
    assert k1 != k2

    # Fake provider counting calls
    calls: list[str] = []

    class _CountingProvider:
        name = "edge_tts"

        def get_capabilities(self): ...
        def health_check(self):
            return True, "ok"
        def list_voices(self, language=None):
            return []
        def generate_segment(self, request):
            calls.append(request.segment_id)
            _synth_wav(request.output_path, duration=0.8)
            from studio.publishing.approvals import compute_sha256

            return SegmentSynthesisResult(
                segment_id=request.segment_id,
                audio_path=str(request.output_path.relative_to(request.project_dir)),
                sample_rate=48000,
                channels=2,
                duration_seconds=0.8,
                voice_id=request.voice,
                provider=TTSProviderType.EDGE_TTS,
                cache_key="0" * 64,
                cached=False,
                checksum=compute_sha256(request.output_path),
            )

        def generate_script(self, script, output_dir, *, cache=None, project_dir=None):
            out = []
            for seg in script.segments:
                ck = compute_segment_cache_key(
                    text=seg.text,
                    provider="edge_tts",
                    voice=script.voice,
                    language=script.language,
                    speed=script.speed,
                    pitch=script.pitch,
                    volume=script.volume,
                    model_version="v1",
                    pronunciations=seg.pronunciations,
                )
                hit = cache.get(ck) if cache else None
                if hit:
                    out.append(hit)
                    continue
                target = cache.target_path_for(seg.id, ck, "wav")
                res = self.generate_segment(
                    type("Req", (), {
                        "segment_id": seg.id,
                        "text": seg.text,
                        "language": script.language,
                        "voice": script.voice,
                        "output_path": target,
                        "project_dir": project_dir,
                    })()
                ).model_copy(update={"cache_key": ck})
                out.append(cache.put(res))
            return out

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    cache = NarrationCache(proj_dir)
    prov = _CountingProvider()

    script_v1 = NarrationScript(
        language="en-US",
        provider=TTSProviderType.EDGE_TTS,
        voice="en-US-AriaNeural",
        segments=[
            NarrationSegment(id="seg1", text="First sentence."),
            NarrationSegment(id="seg2", text="Second sentence."),
        ],
    )
    res1 = prov.generate_script(script_v1, proj_dir / "audio", cache=cache, project_dir=proj_dir)
    assert calls == ["seg1", "seg2"]
    assert all(not r.cached for r in res1)

    # Change ONLY seg2 -> seg1 hits cache, only seg2 regenerates, old seg2 file preserved
    calls.clear()
    script_v2 = NarrationScript(
        language="en-US",
        provider=TTSProviderType.EDGE_TTS,
        voice="en-US-AriaNeural",
        segments=[
            NarrationSegment(id="seg1", text="First sentence."),
            NarrationSegment(id="seg2", text="Updated second sentence."),
        ],
    )
    res2 = prov.generate_script(script_v2, proj_dir / "audio", cache=cache, project_dir=proj_dir)
    assert calls == ["seg2"]
    assert res2[0].cached is True
    assert res2[1].cached is False
    assert (proj_dir / res1[1].audio_path).is_file()

    # Corrupt cached seg1 file -> regenerated cleanly
    (proj_dir / res2[0].audio_path).write_bytes(b"corrupted")
    calls.clear()
    res3 = prov.generate_script(script_v2, proj_dir / "audio", cache=cache, project_dir=proj_dir)
    assert calls == ["seg1"]
    assert res3[0].cached is False


def test_subtitles_word_boundary_and_measured_fallback_and_formats() -> None:
    from studio.audio.models import TimelineNarrationClip

    script = NarrationScript(
        language="en-US",
        provider=TTSProviderType.EDGE_TTS,
        voice="en-US-AriaNeural",
        segments=[
            NarrationSegment(id="s1", text="Mary Celeste sailed cleanly."),
            NarrationSegment(id="s2", text="Zero crew remained aboard. Nobody knows why."),
        ],
    )
    clips = [
        TimelineNarrationClip(
            segment_id="s1",
            audio_path="a/s1.mp3",
            start_seconds=0.0,
            end_seconds=2.0,
            duration_seconds=2.0,
            word_timings=[
                WordTiming(word="Mary", start_seconds=0.0, end_seconds=0.4),
                WordTiming(word="Celeste", start_seconds=0.4, end_seconds=0.9),
                WordTiming(word="sailed", start_seconds=0.95, end_seconds=1.4),
                WordTiming(word="cleanly.", start_seconds=1.45, end_seconds=1.95),
            ],
        ),
        TimelineNarrationClip(
            segment_id="s2",
            audio_path="a/s2.wav",
            start_seconds=2.3,
            end_seconds=5.0,
            duration_seconds=2.7,
            word_timings=[],
        ),
    ]
    gen = SubtitleGenerator()
    doc = gen.generate(project_id="sub-test", script=script, narration_clips=clips, mode="word_highlight")
    assert doc.cues[0].timing_source == "provider_word_boundary"
    assert len(doc.cues[0].words) > 0
    # s2 had no word timings -> does NOT invent word timings!
    s2_cues = [c for c in doc.cues if c.segment_id == "s2"]
    assert all(c.timing_source == "measured_segment_duration" and c.words == [] for c in s2_cues)

    srt = format_srt(doc)
    vtt = format_vtt(doc)
    assert "00:00:00,000 --> " in srt
    assert vtt.startswith("WEBVTT")


def test_audio_timeline_assets_and_approval_invalidation(
    engine: ProjectEngine,
    tmp_path: Path,
) -> None:
    rec, _, _ = engine.create_project("Audio approval invalidation test")
    pdir = rec.project_dir

    # Unsupported audio format rejected
    bad_file = tmp_path / "track.ogg"
    bad_file.write_bytes(b"ogg")
    with pytest.raises(AudioAssetError, match="Unsupported audio format"):
        AudioAssetManager.add_local_asset(
            project_dir=pdir,
            project_id=rec.id,
            source_file=bad_file,
            kind="music",
        )

    # Create valid music + sfx WAVs
    music_src = tmp_path / "bg.wav"
    sfx_src = tmp_path / "whoosh.wav"
    _synth_wav(music_src, duration=2.0, freq=220, amp=0.15)
    _synth_wav(sfx_src, duration=0.5, freq=880, amp=0.35)

    m_entry = AudioAssetManager.add_local_asset(
        project_dir=pdir, project_id=rec.id, source_file=music_src, kind="music", licence="CC0"
    )
    s_entry = AudioAssetManager.add_local_asset(
        project_dir=pdir, project_id=rec.id, source_file=sfx_src, kind="sfx", licence="CC0"
    )
    assert m_entry.sample_rate == 48000

    # Timeline rejects narration longer than video
    from studio.audio.models import SegmentSynthesisResult

    long_seg = SegmentSynthesisResult(
        segment_id="s1",
        audio_path="audio/s1.wav",
        sample_rate=48000,
        channels=2,
        duration_seconds=8.0,
        voice_id="v",
        provider=TTSProviderType.EDGE_TTS,
        cache_key="a" * 64,
        checksum="b" * 64,
    )
    long_script = NarrationScript(
        language="en-US",
        provider=TTSProviderType.EDGE_TTS,
        voice="v",
        segments=[NarrationSegment(id="s1", text="Too long")],
    )
    with pytest.raises(AudioDurationMismatchError, match="exceeds target video duration"):
        AudioTimelineBuilder.build(
            project_dir=pdir,
            project_id=rec.id,
            script=long_script,
            segment_results=[long_seg],
            target_video_duration=4.0,
        )

    # Timeline places SFX relative to scene_start
    sb = Storyboard(
        project_id=rec.id,
        total_duration=4.0,
        scenes=[
            SceneSpec(scene_id="intro", order=1, title="A", start_time=0.0, duration=2.0),
            SceneSpec(scene_id="reveal", order=2, title="B", start_time=2.0, duration=2.0),
        ],
    )
    plan = AudioTimelineBuilder.build(
        project_dir=pdir,
        project_id=rec.id,
        mix_spec=AudioMixSpec(
            project_id=rec.id,
            music=MusicTrackConfig(asset_id=m_entry.asset_id, loop=True),
            sfx=[SFXTrackConfig(sfx_id="hit", asset_id=s_entry.asset_id, relative_to="scene_start", scene_id="reveal", offset_seconds=0.25)],
        ),
        storyboard=sb,
        target_video_duration=4.0,
    )
    assert plan.sfx_clips[0].start_seconds == 2.25
    assert plan.music_clip is not None and plan.music_clip.duration_seconds == 4.0

    # Audio QA rejects missing file
    qa_missing = AudioQualityAuditor().audit(
        project_id=rec.id,
        project_dir=pdir,
        audio_path=pdir / "audio" / "missing.wav",
    )
    assert not qa_missing.passed

    # Approval invalidation when audio mix changes
    video_file = pdir / "renders" / "final_v1.mp4"
    video_file.parent.mkdir(parents=True, exist_ok=True)
    video_file.write_bytes(b"final-video-v1")
    meta_file = pdir / "publishing" / "metadata.json"
    meta_file.parent.mkdir(parents=True, exist_ok=True)
    meta_file.write_text(
        YouTubeMetadata(title="Test", description="Desc", visibility=YouTubeVisibility.PRIVATE).model_dump_json(),
        encoding="utf-8",
    )
    approvals = ApprovalManager()
    approvals.approve_artifact(project_dir=pdir, stage=ApprovalStage.FINAL_VIDEO, artifact_rel_path="renders/final_v1.mp4")
    approvals.approve_artifact(project_dir=pdir, stage=ApprovalStage.METADATA, artifact_rel_path="publishing/metadata.json")

    # Mix audio -> must invalidate prior FINAL_VIDEO approval
    engine.mix_audio(rec.id, music_file=music_src, music_loop=True, target_duration=2.0)
    with pytest.raises(PublishingRejectedError, match="final_video"):
        PublishingPolicy().validate_ready_to_publish(project_dir=pdir)
