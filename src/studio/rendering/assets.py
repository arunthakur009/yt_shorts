"""Project-local asset resolution, integrity verification, and manifest registration."""

from __future__ import annotations

import json
import mimetypes
from dataclasses import dataclass
from pathlib import Path

from studio.config import ASSET_MANIFEST_FILENAME
from studio.publishing.approvals import compute_sha256
from studio.schemas import AssetManifest, AssetMetadata, AssetType, Storyboard, utc_now


class AssetResolutionError(Exception):
    """Base error for project-local asset validation failures."""


class MissingAssetError(AssetResolutionError):
    """Raised when a storyboard references a missing or corrupted project asset."""


@dataclass(frozen=True)
class ResolvedAsset:
    """Verified on-disk asset resolved relative to the project root."""

    key: str
    relative_path: str
    absolute_path: Path
    sha256: str
    size_bytes: int


class AssetResolver:
    """Resolves and verifies project-local assets without modifying source files."""

    @staticmethod
    def load_manifest(project_dir: Path, project_id: str) -> AssetManifest:
        """Load assets/asset_manifest.json or return an empty manifest."""
        manifest_path = project_dir / ASSET_MANIFEST_FILENAME
        if not manifest_path.is_file():
            return AssetManifest(project_id=project_id, updated_at=utc_now(), assets=[])
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        return AssetManifest.model_validate(payload)

    @staticmethod
    def save_manifest(project_dir: Path, manifest: AssetManifest) -> Path:
        """Persist assets/asset_manifest.json cleanly."""
        manifest_path = project_dir / ASSET_MANIFEST_FILENAME
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            manifest.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        return manifest_path

    @staticmethod
    def _ensure_inside_project(project_dir: Path, candidate: Path) -> Path:
        resolved_root = project_dir.resolve()
        resolved_target = candidate.resolve()
        try:
            resolved_target.relative_to(resolved_root)
        except ValueError as exc:
            raise AssetResolutionError(
                f"Asset path escapes project directory: {candidate}"
            ) from exc
        return resolved_target

    @classmethod
    def resolve_storyboard_assets(
        cls,
        *,
        project_dir: Path,
        storyboard: Storyboard,
    ) -> dict[str, ResolvedAsset]:
        """Resolve and checksum-verify every asset referenced by `storyboard`."""
        manifest = cls.load_manifest(project_dir, storyboard.project_id)
        by_id: dict[str, AssetMetadata] = {a.asset_id: a for a in manifest.assets}
        by_rel: dict[str, AssetMetadata] = {a.relative_path: a for a in manifest.assets}

        resolved: dict[str, ResolvedAsset] = {}
        for scene in storyboard.scenes:
            refs: list[str] = list(scene.asset_refs)
            image_path = scene.visual_spec.get("image_path")
            if isinstance(image_path, str) and image_path.strip() and image_path not in refs:
                refs.append(image_path.strip())

            for ref in refs:
                if ref in resolved:
                    continue

                meta = by_id.get(ref) or by_rel.get(ref)
                rel_path = meta.relative_path if meta is not None else ref
                target = cls._ensure_inside_project(project_dir, project_dir / rel_path)
                if not target.is_file():
                    raise MissingAssetError(
                        f"Scene '{scene.scene_id}' references missing asset '{ref}' "
                        f"(expected at {target})."
                    )

                actual_sha = compute_sha256(target)
                actual_size = target.stat().st_size
                if meta is not None:
                    if actual_sha != meta.sha256:
                        raise MissingAssetError(
                            f"Asset '{ref}' SHA-256 mismatch: manifest={meta.sha256[:12]}, "
                            f"disk={actual_sha[:12]}."
                        )
                    if actual_size != meta.size_bytes:
                        raise MissingAssetError(
                            f"Asset '{ref}' size mismatch: manifest={meta.size_bytes}, disk={actual_size}."
                        )

                resolved[ref] = ResolvedAsset(
                    key=ref,
                    relative_path=str(target.relative_to(project_dir.resolve())),
                    absolute_path=target,
                    sha256=actual_sha,
                    size_bytes=actual_size,
                )

        return resolved

    @classmethod
    def register_asset(
        cls,
        *,
        project_dir: Path,
        project_id: str,
        asset_id: str,
        asset_type: AssetType,
        relative_path: str,
        source: str = "rendered",
        metadata: dict[str, object] | None = None,
    ) -> AssetMetadata:
        """Register or update a generated asset in assets/asset_manifest.json."""
        target = cls._ensure_inside_project(project_dir, project_dir / relative_path)
        if not target.is_file():
            raise MissingAssetError(f"Cannot register missing asset: {target}")

        now = utc_now()
        manifest = cls.load_manifest(project_dir, project_id)
        mime_type, _ = mimetypes.guess_type(target.name)
        entry = AssetMetadata(
            asset_id=asset_id,
            asset_type=asset_type,
            relative_path=str(target.relative_to(project_dir.resolve())),
            sha256=compute_sha256(target),
            size_bytes=target.stat().st_size,
            mime_type=mime_type or "application/octet-stream",
            created_at=now,
            source=source,
            metadata=dict(metadata or {}),
        )
        updated_assets = [a for a in manifest.assets if a.asset_id != asset_id]
        updated_assets.append(entry)
        cls.save_manifest(
            project_dir,
            manifest.model_copy(update={"updated_at": now, "assets": updated_assets}),
        )
        return entry
