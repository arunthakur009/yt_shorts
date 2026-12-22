"""Tests for Pydantic schemas, strict validation, and JSON Schema export."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from studio.schemas import (
    CreativeBrief,
    LifecycleStage,
    ProjectConfig,
    SceneSpec,
    Storyboard,
    export_json_schemas,
    utc_now,
)


def test_section6_project_yaml_example_validates() -> None:
    sample_yaml = """
project:
  id: mary-celeste
  title: The Mystery of the Mary Celeste
  format: youtube_short
  status: draft

video:
  width: 1080
  height: 1920
  fps: 30
  aspect_ratio: "9:16"
  target_duration: 45
  minimum_duration: 30
  maximum_duration: 60

creative:
  original_prompt: "Create a cinematic Short about the Mary Celeste mystery"
  visual_style: cinematic
  visual_backend: code_driven
  narration: true
  captions: true

production:
  status: not_started
  renderer: null
  assets_generated: false
  audio_generated: false
  render_completed: false
  qa_passed: false

publishing:
  mode: approval_required
  default_visibility: private
  final_video_approved: false
  metadata_approved: false
  uploaded: false
"""
    config = ProjectConfig.model_validate(yaml.safe_load(sample_yaml))
    assert config.project.id == "mary-celeste"
    assert config.project.status == LifecycleStage.DRAFT
    assert config.video.width == 1080
    assert config.video.height == 1920
    assert config.video.fps == 30
    assert config.publishing.default_visibility.value == "private"


def test_project_schema_rejects_unknown_keys_and_invalid_values() -> None:
    valid_payload = {
        "project": {
            "id": "valid-project-123",
            "title": "Valid Project",
            "format": "youtube_short",
            "status": "draft",
        },
        "creative": {
            "original_prompt": "Test prompt",
        },
    }

    # Unknown top-level key rejected
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate({**valid_payload, "unexpected_section": {}})

    # Unsupported visual style rejected
    bad_style = {
        **valid_payload,
        "creative": {"original_prompt": "Test prompt", "visual_style": "oil_painting"},
    }
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(bad_style)

    # Non-9:16 resolution rejected
    bad_video = {
        **valid_payload,
        "video": {"width": 1920, "height": 1080},
    }
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(bad_video)

    # Duration bounds enforced
    bad_duration = {
        **valid_payload,
        "video": {"minimum_duration": 50, "target_duration": 45, "maximum_duration": 60},
    }
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(bad_duration)


def test_creative_brief_and_storyboard_validation_and_schema_export(tmp_path: Path) -> None:
    brief = CreativeBrief(
        project_id="mary-celeste-123456",
        title="Mary Celeste",
        original_prompt="Create a cinematic Short about the Mary Celeste mystery",
        hook="In 1872, a ship was found sailing cleanly with zero crew aboard.",
        core_narrative="Explore the timeline and leading theories behind the Mary Celeste.",
        created_at=utc_now(),
    )
    assert brief.target_duration_seconds == 45

    storyboard = Storyboard(
        project_id="mary-celeste-123456",
        total_duration=35.0,
        scenes=[
            SceneSpec(scene_id="hook", order=1, title="Hook", start_time=0.0, duration=5.0),
            SceneSpec(scene_id="body", order=2, title="Mystery", start_time=5.0, duration=20.0),
            SceneSpec(scene_id="end", order=3, title="Closing", start_time=25.0, duration=10.0),
        ],
    )
    assert len(storyboard.scenes) == 3

    # Non-sequential scene order fails
    with pytest.raises(ValidationError):
        Storyboard(
            project_id="mary-celeste-123456",
            total_duration=35.0,
            scenes=[
                SceneSpec(scene_id="hook", order=1, title="Hook", start_time=0.0, duration=15.0),
                SceneSpec(scene_id="end", order=3, title="Closing", start_time=15.0, duration=20.0),
            ],
        )

    written = export_json_schemas(tmp_path / "schemas")
    assert "project_config" in written
    assert "storyboard" in written
    assert "approval_record" in written
    for path in written.values():
        assert path.is_file()
        assert path.stat().st_size > 0
