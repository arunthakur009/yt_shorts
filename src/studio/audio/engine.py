"""Orchestration engine for narration synthesis, subtitles, mixing, and audio QA."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import yaml

from studio.audio.assets import AudioAssetManager
from studio.audio.base import (
    AUDIO_MANIFEST_FILENAME,
    AUDIO_MIX_SPEC_FILENAME,
    AUDIO_QA_REPORT_FILENAME,
    FINAL_AUDIO_MIX_FILENAME,
    NARRATION_SCRIPT_FILENAME,
    AudioError,
)
from studio.audio.cache import NarrationCache
from studio.audio.composition import FFmpegAudioMixer
from studio.audio.models import (
    AudioMixSpec,
    AudioProjectManifest,
    AudioQualityReport,
    AudioTimelinePlan,
    MusicTrackConfig,
    NarrationScript,
    SegmentSynthesisResult,
    SFXTrackConfig,
    SubtitleDocument,
    SubtitleMode,
    SubtitleStyle,
    TTSProviderType,
)
from studio.audio.providers import TTSProvider, resolve_tts_provider
from studio.audio.quality import AudioQualityAuditor
from studio.audio.subtitles import SubtitleGenerator
from studio.audio.timeline import AudioTimelineBuilder
from studio.config import PROJECT_CONFIG_FILENAME, PROJECT_MANIFEST_FILENAME
from studio.publishing.approvals import ApprovalManager, compute_sha256
from studio.rendering.assets import AssetResolver
from studio.schemas import (
    ApprovalStage,
    AssetType,
    ProjectConfig,
    ProjectManifest,
    Storyboard,
    utc_now,
)


@dataclass(frozen=True)
class NarrationGenerationOutcome:
    """Result returned by AudioEngine.generate_narration."""

    script: NarrationScript
    segments: list[SegmentSynthesisResult]
    subtitles: SubtitleDocument
    subtitle_files: dict[str, Path]
    manifest: AudioProjectManifest


@dataclass(frozen=True)
class AudioMixOutcome:
    """Result returned by AudioEngine.mix_audio."""

    plan: AudioTimelinePlan
    mix_path: Path
    qa_report: AudioQualityReport
    manifest: AudioProjectManifest


class AudioEngine:
    """Coordinates TTS synthesis, subtitles, audio assets, FFmpeg mixing, and QA."""

    def __init__(
        self,
        *,
        mixer: FFmpegAudioMixer | None = None,
        auditor: AudioQualityAuditor | None = None,
        subtitle_generator: SubtitleGenerator | None = None,
    ) -> None:
        self.mixer = mixer or FFmpegAudioMixer()
        self.auditor = auditor or AudioQualityAuditor()
        self.subtitle_generator = subtitle_generator or SubtitleGenerator()
        self.approval_manager = ApprovalManager()

    @staticmethod
    def load_manifest(project_dir: Path, project_id: str) -> AudioProjectManifest:
        path = project_dir / AUDIO_MANIFEST_FILENAME
        if not path.is_file():
            return AudioProjectManifest(project_id=project_id, updated_at=utc_now())
        return AudioProjectManifest.model_validate(
            json.loads(path.read_text(encoding="utf-8"))
        )

    @staticmethod
    def save_manifest(project_dir: Path, manifest: AudioProjectManifest) -> Path:
        path = project_dir / AUDIO_MANIFEST_FILENAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return path

    @staticmethod
    def _load_optional_storyboard(project_dir: Path) -> Storyboard | None:
        sb_path = project_dir / "storyboard" / "storyboard.json"
        if not sb_path.is_file():
            return None
        return Storyboard.model_validate(json.loads(sb_path.read_text(encoding="utf-8")))

    @staticmethod
    def _compute_input_checksums(
        project_dir: Path,
        manifest: AudioProjectManifest,
    ) -> dict[str, str]:
        checksums: dict[str, str] = {}
        script_file = project_dir / NARRATION_SCRIPT_FILENAME
        if script_file.is_file():
            checksums[NARRATION_SCRIPT_FILENAME] = compute_sha256(script_file)
        for seg in manifest.narration_segments:
            p = project_dir / seg.audio_path
            if p.is_file():
                checksums[seg.audio_path] = compute_sha256(p)
        for sub_rel in manifest.subtitles.values():
            p = project_dir / sub_rel
            if p.is_file():
                checksums[sub_rel] = compute_sha256(p)
        mix_spec_file = project_dir / AUDIO_MIX_SPEC_FILENAME
        if mix_spec_file.is_file():
            checksums[AUDIO_MIX_SPEC_FILENAME] = compute_sha256(mix_spec_file)
        if manifest.mix_output:
            p = project_dir / manifest.mix_output
            if p.is_file():
                checksums[manifest.mix_output] = compute_sha256(p)
        lib = AudioAssetManager.load_library(project_dir, manifest.project_id)
        for asset in lib.assets:
            p = project_dir / asset.relative_path
            if p.is_file():
                checksums[asset.relative_path] = compute_sha256(p)
        return checksums

    def generate_narration(
        self,
        *,
        project_dir: Path,
        project_id: str,
        script_file: Path | None = None,
        script: NarrationScript | None = None,
        provider_override: str | None = None,
        voice_override: str | None = None,
        subtitle_mode: SubtitleMode = "phrase",
        subtitle_style: SubtitleStyle | None = None,
        provider_instance: TTSProvider | None = None,
    ) -> NarrationGenerationOutcome:
        """Validate narration script, synthesize segments with caching, and build subtitles."""
        if script is None:
            src_path = script_file or (project_dir / NARRATION_SCRIPT_FILENAME)
            if not src_path.is_file():
                raise AudioError(
                    f"Narration script file not found: {src_path}. "
                    "Provide --script-file <path> or save audio/narration_script.json."
                )
            script = NarrationScript.model_validate(
                json.loads(src_path.read_text(encoding="utf-8"))
            )

        updates: dict[str, object] = {}
        if provider_override is not None:
            updates["provider"] = TTSProviderType(provider_override)
        if voice_override is not None:
            updates["voice"] = voice_override
        if updates:
            script = script.model_copy(update=updates)

        storyboard = self._load_optional_storyboard(project_dir)
        if storyboard is not None:
            script.validate_against_storyboard(storyboard)

        # Persist canonical narration script copy inside project
        saved_script_path = project_dir / NARRATION_SCRIPT_FILENAME
        saved_script_path.parent.mkdir(parents=True, exist_ok=True)
        saved_script_path.write_text(
            script.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )

        provider = provider_instance or resolve_tts_provider(script.provider)
        cache = NarrationCache(project_dir)
        narration_dir = project_dir / "audio" / "narration"
        segments = provider.generate_script(
            script,
            narration_dir,
            cache=cache,
            project_dir=project_dir,
        )

        timeline = AudioTimelineBuilder.build(
            project_dir=project_dir,
            project_id=project_id,
            script=script,
            segment_results=segments,
            storyboard=storyboard,
        )

        subtitle_doc = self.subtitle_generator.generate(
            project_id=project_id,
            script=script,
            narration_clips=timeline.narration_clips,
            mode=subtitle_mode,
            style=subtitle_style,
        )
        sub_files = self.subtitle_generator.write_files(
            document=subtitle_doc,
            output_dir=project_dir / "audio" / "subtitles",
        )
        sub_rels = {
            fmt: str(path.resolve().relative_to(project_dir.resolve()))
            for fmt, path in sub_files.items()
        }

        for fmt, rel in sub_rels.items():
            AssetResolver.register_asset(
                project_dir=project_dir,
                project_id=project_id,
                asset_id=f"subtitles-{fmt}",
                asset_type=AssetType.SUBTITLE,
                relative_path=rel,
                source="subtitle_generator",
            )
        for seg in segments:
            AssetResolver.register_asset(
                project_dir=project_dir,
                project_id=project_id,
                asset_id=f"narration-{seg.segment_id}",
                asset_type=AssetType.NARRATION,
                relative_path=seg.audio_path,
                source=seg.provider.value,
            )

        manifest = self.load_manifest(project_dir, project_id)
        manifest = manifest.model_copy(
            update={
                "updated_at": utc_now(),
                "audio_mode": "narration_and_mix",
                "provider": script.provider,
                "voice": script.voice,
                "script_checksum": compute_sha256(saved_script_path),
                "narration_segments": segments,
                "subtitles": sub_rels,
            }
        )
        manifest = manifest.model_copy(
            update={"input_checksums": self._compute_input_checksums(project_dir, manifest)}
        )
        self.save_manifest(project_dir, manifest)

        self._record_audio_artifacts_and_invalidate(project_dir, manifest)
        return NarrationGenerationOutcome(
            script=script,
            segments=segments,
            subtitles=subtitle_doc,
            subtitle_files=sub_files,
            manifest=manifest,
        )

    def mix_audio(
        self,
        *,
        project_dir: Path,
        project_id: str,
        mix_spec: AudioMixSpec | None = None,
        music_file: Path | None = None,
        music_volume: float = 0.25,
        music_loop: bool = False,
        ducking_enabled: bool = True,
        sfx_configs: list[tuple[Path, float, str | None, str | None]] | None = None,
        target_video_duration: float | None = None,
        overwrite: bool = True,
    ) -> AudioMixOutcome:
        """Mix narration, music, and SFX into final_mix.wav and run AudioQualityAuditor."""
        manifest = self.load_manifest(project_dir, project_id)
        script_path = project_dir / NARRATION_SCRIPT_FILENAME
        script = (
            NarrationScript.model_validate(json.loads(script_path.read_text(encoding="utf-8")))
            if script_path.is_file()
            else None
        )
        storyboard = self._load_optional_storyboard(project_dir)
        if target_video_duration is None and storyboard is not None:
            target_video_duration = storyboard.total_duration

        if mix_spec is None:
            spec_file = project_dir / AUDIO_MIX_SPEC_FILENAME
            if spec_file.is_file() and music_file is None and not sfx_configs:
                mix_spec = AudioMixSpec.model_validate(
                    json.loads(spec_file.read_text(encoding="utf-8"))
                )
            else:
                music_cfg: MusicTrackConfig | None = None
                if music_file is not None:
                    m_entry = AudioAssetManager.add_local_asset(
                        project_dir=project_dir,
                        project_id=project_id,
                        source_file=music_file,
                        kind="music",
                    )
                    music_cfg = MusicTrackConfig(
                        asset_id=m_entry.asset_id,
                        volume=music_volume,
                        loop=music_loop,
                        ducking_enabled=ducking_enabled,
                    )
                sfx_list: list[SFXTrackConfig] = []
                for idx, (s_file, offset_s, scene_id, seg_id) in enumerate(sfx_configs or []):
                    s_entry = AudioAssetManager.add_local_asset(
                        project_dir=project_dir,
                        project_id=project_id,
                        source_file=s_file,
                        kind="sfx",
                    )
                    rel_to = (
                        "scene_start"
                        if scene_id
                        else ("narration_segment" if seg_id else "timeline")
                    )
                    sfx_list.append(
                        SFXTrackConfig(
                            sfx_id=f"sfx_{idx + 1}",
                            asset_id=s_entry.asset_id,
                            relative_to=rel_to,  # type: ignore[arg-type]
                            scene_id=scene_id,
                            segment_id=seg_id,
                            offset_seconds=offset_s,
                        )
                    )
                mix_spec = AudioMixSpec(
                    project_id=project_id,
                    music=music_cfg,
                    sfx=sfx_list,
                )

        spec_path = project_dir / AUDIO_MIX_SPEC_FILENAME
        spec_path.parent.mkdir(parents=True, exist_ok=True)
        spec_path.write_text(mix_spec.model_dump_json(indent=2) + "\n", encoding="utf-8")

        plan = AudioTimelineBuilder.build(
            project_dir=project_dir,
            project_id=project_id,
            script=script,
            segment_results=manifest.narration_segments,
            mix_spec=mix_spec,
            storyboard=storyboard,
            target_video_duration=target_video_duration,
        )

        mix_out = project_dir / FINAL_AUDIO_MIX_FILENAME
        _, _, mix_checksum = self.mixer.mix(
            project_dir=project_dir,
            plan=plan,
            mix_spec=mix_spec,
            output_path=mix_out,
            overwrite=overwrite,
        )

        qa_report = self.auditor.audit(
            project_id=project_id,
            project_dir=project_dir,
            audio_path=mix_out,
            expected_duration_seconds=plan.total_duration_seconds,
            expected_sample_rate=mix_spec.sample_rate,
            expected_channels=mix_spec.channels,
        )
        qa_path = project_dir / AUDIO_QA_REPORT_FILENAME
        qa_path.parent.mkdir(parents=True, exist_ok=True)
        qa_path.write_text(qa_report.model_dump_json(indent=2) + "\n", encoding="utf-8")

        mode = "narration_and_mix" if manifest.narration_segments else "music_only"
        AssetResolver.register_asset(
            project_dir=project_dir,
            project_id=project_id,
            asset_id="final-audio-mix",
            asset_type=AssetType.AUDIO,
            relative_path=FINAL_AUDIO_MIX_FILENAME,
            source="ffmpeg_audio_mixer",
        )

        manifest = manifest.model_copy(
            update={
                "updated_at": utc_now(),
                "audio_mode": mode,  # type: ignore[arg-type]
                "mix_output": FINAL_AUDIO_MIX_FILENAME,
                "mix_checksum": mix_checksum,
            }
        )
        manifest = manifest.model_copy(
            update={"input_checksums": self._compute_input_checksums(project_dir, manifest)}
        )
        self.save_manifest(project_dir, manifest)

        cfg_path = project_dir / PROJECT_CONFIG_FILENAME
        if cfg_path.is_file():
            cfg = ProjectConfig.model_validate(
                yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            )
            cfg.production.audio_generated = qa_report.passed
            cfg_path.write_text(
                yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False),
                encoding="utf-8",
            )

        self._record_audio_artifacts_and_invalidate(project_dir, manifest)
        return AudioMixOutcome(
            plan=plan,
            mix_path=mix_out,
            qa_report=qa_report,
            manifest=manifest,
        )

    def _record_audio_artifacts_and_invalidate(
        self,
        project_dir: Path,
        audio_manifest: AudioProjectManifest,
    ) -> None:
        """Persist audio artifact pointers and invalidate prior video approvals on audio edits."""
        pm_path = project_dir / PROJECT_MANIFEST_FILENAME
        if pm_path.is_file():
            pm = ProjectManifest.model_validate(json.loads(pm_path.read_text(encoding="utf-8")))
            artifacts = dict(pm.artifacts)
            artifacts["audio_manifest"] = AUDIO_MANIFEST_FILENAME
            if audio_manifest.mix_output:
                artifacts["audio_mix"] = audio_manifest.mix_output
            for fmt, rel in audio_manifest.subtitles.items():
                artifacts[f"subtitles_{fmt}"] = rel
            pm = pm.model_copy(update={"updated_at": utc_now(), "artifacts": artifacts})
            pm_path.write_text(pm.model_dump_json(indent=2) + "\n", encoding="utf-8")

        # Any update to narration, music, SFX, subtitles, or audio mix invalidates prior video approval
        self.approval_manager.invalidate_if_artifact_replaced(
            project_dir,
            ApprovalStage.FINAL_VIDEO,
            "__audio_updated__",
        )
