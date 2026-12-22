"""Tests for ProjectEngine, prompt preservation, SQLite registry, and validation."""

from __future__ import annotations

import re

from studio.config import (
    APPROVAL_LEDGER_FILENAME,
    ASSET_MANIFEST_FILENAME,
    ORIGINAL_PROMPT_FILENAME,
    PROJECT_CONFIG_FILENAME,
    PROJECT_MANIFEST_FILENAME,
    PROJECT_REQUIRED_DIRS,
    StudioPaths,
)
from studio.project import ProjectEngine
from studio.registry import ProjectRegistry
from studio.schemas import AssetManifest, AssetMetadata, AssetType, LifecycleStage, utc_now


def test_prompt_preservation_and_default_shorts_config(
    engine: ProjectEngine,
) -> None:
    exact_prompt = (
        "  Create a cinematic Short about the Mary Celeste mystery!\n"
        "Include timeline clues & eerie ocean visuals.  "
    )
    record, config, manifest = engine.create_project(exact_prompt)

    assert config.creative.original_prompt == exact_prompt
    assert manifest.original_prompt == exact_prompt
    saved_txt = (record.project_dir / ORIGINAL_PROMPT_FILENAME).read_text(encoding="utf-8")
    assert saved_txt == exact_prompt

    # Default Shorts settings
    assert config.project.format.value == "youtube_short"
    assert config.project.status == LifecycleStage.DRAFT
    assert config.video.aspect_ratio == "9:16"
    assert config.video.width == 1080
    assert config.video.height == 1920
    assert config.video.fps == 30
    assert config.video.minimum_duration == 30
    assert config.video.target_duration == 45
    assert config.video.maximum_duration == 60
    assert config.creative.visual_backend.value == "code_driven"
    assert config.publishing.mode.value == "approval_required"
    assert config.publishing.default_visibility.value == "private"

    # Required directory layout and files
    for subdir in PROJECT_REQUIRED_DIRS:
        assert (record.project_dir / subdir).is_dir()
    for rel in (
        PROJECT_CONFIG_FILENAME,
        PROJECT_MANIFEST_FILENAME,
        ASSET_MANIFEST_FILENAME,
        APPROVAL_LEDGER_FILENAME,
        ORIGINAL_PROMPT_FILENAME,
    ):
        assert (record.project_dir / rel).is_file()


def test_unique_project_ids_and_safe_directory_names(engine: ProjectEngine) -> None:
    tricky_prompt = "../../Voyager 1: Pale Blue Dot?! 🚀 / Deep Space Mysteries!!!"
    rec1, _, _ = engine.create_project(tricky_prompt)
    rec2, _, _ = engine.create_project(tricky_prompt)

    assert rec1.id != rec2.id
    for rec in (rec1, rec2):
        assert re.fullmatch(r"[a-z0-9][a-z0-9-]*[a-z0-9]", rec.id)
        assert rec.project_dir.parent == engine.paths.projects_dir
        assert rec.project_dir.name == rec.id
        assert ".." not in rec.project_dir.name


def test_sqlite_registration_listing_and_detail_retrieval(
    isolated_paths: StudioPaths,
) -> None:
    engine = ProjectEngine(paths=isolated_paths)
    rec1, _, _ = engine.create_project("Explain why rogue waves happen", template="educational")
    rec2, _, _ = engine.create_project("The Dyatlov Pass incident", template="documentary")

    # Open a brand-new registry instance to confirm SQLite persistence on disk
    fresh_registry = ProjectRegistry(isolated_paths.db_path)
    assert fresh_registry.get_schema_version() >= 1

    listed = fresh_registry.list_projects()
    listed_ids = {item.id for item in listed}
    assert listed_ids == {rec1.id, rec2.id}

    details = engine.show_project(rec1.id)
    assert details.record.id == rec1.id
    assert details.config.creative.visual_style.value == "educational"
    assert details.config.creative.original_prompt == "Explain why rogue waves happen"
    assert len(details.artifacts) >= 4


def test_missing_required_file_and_registry_consistency_detection(
    engine: ProjectEngine,
) -> None:
    rec, _, _ = engine.create_project("Mystery of the Antikythera mechanism")
    assert engine.validate_project(rec.id).is_valid

    # Delete a required file -> validate detects it
    prompt_file = rec.project_dir / ORIGINAL_PROMPT_FILENAME
    prompt_file.unlink()
    missing_result = engine.validate_project(rec.id)
    assert not missing_result.is_valid
    assert any("original_prompt.txt" in err for err in missing_result.errors)

    # Restore prompt file and verify pass
    prompt_file.write_text("Mystery of the Antikythera mechanism", encoding="utf-8")
    assert engine.validate_project(rec.id).is_valid

    # Corrupt SQLite status out-of-band -> consistency check detects drift
    engine.registry.update_lifecycle(
        project_id=rec.id,
        lifecycle_status=LifecycleStage.SCRIPT,
        failed_stage=None,
        updated_at=utc_now(),
        from_stage=LifecycleStage.DRAFT,
        event_type="transition",
    )
    drift_result = engine.validate_project(rec.id)
    assert not drift_result.is_valid
    assert any("status" in err.lower() for err in drift_result.errors)


def test_asset_manifest_checksum_integrity_in_validation(engine: ProjectEngine) -> None:
    rec, _, _ = engine.create_project("Deep sea hydrothermal vents")
    asset_file = rec.project_dir / "assets" / "diagram.svg"
    asset_file.write_text("<svg>v1</svg>", encoding="utf-8")

    manifest = AssetManifest(
        project_id=rec.id,
        updated_at=utc_now(),
        assets=[
            AssetMetadata(
                asset_id="diagram-1",
                asset_type=AssetType.IMAGE,
                relative_path="assets/diagram.svg",
                sha256="0" * 64,
                size_bytes=asset_file.stat().st_size,
                mime_type="image/svg+xml",
                created_at=utc_now(),
            )
        ],
    )
    (rec.project_dir / ASSET_MANIFEST_FILENAME).write_text(
        manifest.model_dump_json(indent=2),
        encoding="utf-8",
    )
    result = engine.validate_project(rec.id)
    assert not result.is_valid
    assert any("SHA-256 mismatch" in err for err in result.errors)
