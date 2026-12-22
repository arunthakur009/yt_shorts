"""JSON Schema export utilities for studio domain models."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from studio.schemas.approval import ApprovalLedger, ApprovalRecord
from studio.schemas.asset import AssetManifest, AssetMetadata
from studio.schemas.creative import CreativeBrief
from studio.schemas.project import ProjectConfig, ProjectManifest
from studio.schemas.publishing import (
    PublishingConfig,
    PublishRequest,
    PublishResult,
    YouTubeMetadata,
)
from studio.schemas.quality import QualityReport
from studio.schemas.storyboard import SceneSpec, Storyboard

SCHEMA_MODELS: dict[str, type[BaseModel]] = {
    "project_config": ProjectConfig,
    "project_manifest": ProjectManifest,
    "creative_brief": CreativeBrief,
    "storyboard": Storyboard,
    "scene": SceneSpec,
    "asset_metadata": AssetMetadata,
    "asset_manifest": AssetManifest,
    "approval_record": ApprovalRecord,
    "approval_ledger": ApprovalLedger,
    "publishing_config": PublishingConfig,
    "youtube_metadata": YouTubeMetadata,
    "publish_request": PublishRequest,
    "publish_result": PublishResult,
    "quality_report": QualityReport,
}


def export_json_schemas(output_dir: Path) -> dict[str, Path]:
    """Export JSON Schema files for all core Pydantic models."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for name, model in SCHEMA_MODELS.items():
        schema_path = output_dir / f"{name}.schema.json"
        schema_payload = json.dumps(model.model_json_schema(), indent=2) + "\n"
        schema_path.write_text(schema_payload, encoding="utf-8")
        written[name] = schema_path
    return written
