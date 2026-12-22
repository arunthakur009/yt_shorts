"""Asset metadata and asset manifest schemas."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import Field

from studio.config import SCHEMA_VERSION
from studio.schemas.common import StrictModel


class AssetType(str, Enum):
    """Supported asset categories within a project."""

    IMAGE = "image"
    AUDIO = "audio"
    NARRATION = "narration"
    MUSIC = "music"
    SFX = "sfx"
    SCENE_CODE = "scene_code"
    VIDEO = "video"
    SUBTITLE = "subtitle"
    OTHER = "other"


class AssetMetadata(StrictModel):
    """Checksummed metadata entry for a single project asset."""

    asset_id: str = Field(..., min_length=1)
    asset_type: AssetType
    relative_path: str = Field(..., min_length=1)
    sha256: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    size_bytes: int = Field(..., ge=0)
    mime_type: str = Field(default="application/octet-stream", min_length=1)
    created_at: datetime
    source: str = Field(default="generated", min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AssetManifest(StrictModel):
    """Manifest tracking all registered assets for a project."""

    schema_version: str = SCHEMA_VERSION
    project_id: str = Field(..., min_length=3)
    updated_at: datetime
    assets: list[AssetMetadata] = Field(default_factory=list)
