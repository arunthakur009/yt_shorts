"""Project-local music and sound-effect asset library with provenance & checksums."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Literal

from studio.audio.base import AUDIO_ASSET_LIBRARY_FILENAME, AudioAssetError
from studio.audio.models import AudioAssetEntry, AudioAssetLibrary
from studio.audio.providers.base import probe_audio_file
from studio.publishing.approvals import compute_sha256
from studio.schemas import utc_now

SUPPORTED_AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp3", ".wav", ".flac", ".m4a", ".aac"}
)


def _slugify_asset_id(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")
    return cleaned or "audio-asset"


class AudioAssetManager:
    """Manages project-local music and SFX assets without modifying originals."""

    @staticmethod
    def load_library(project_dir: Path, project_id: str) -> AudioAssetLibrary:
        lib_path = project_dir / AUDIO_ASSET_LIBRARY_FILENAME
        if not lib_path.is_file():
            return AudioAssetLibrary(project_id=project_id, updated_at=utc_now(), assets=[])
        return AudioAssetLibrary.model_validate(
            json.loads(lib_path.read_text(encoding="utf-8"))
        )

    @staticmethod
    def save_library(project_dir: Path, library: AudioAssetLibrary) -> Path:
        lib_path = project_dir / AUDIO_ASSET_LIBRARY_FILENAME
        lib_path.parent.mkdir(parents=True, exist_ok=True)
        lib_path.write_text(
            library.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        return lib_path

    @classmethod
    def add_local_asset(
        cls,
        *,
        project_dir: Path,
        project_id: str,
        source_file: Path,
        kind: Literal["music", "sfx"],
        asset_id: str | None = None,
        source: str = "local_file",
        licence: str = "unspecified_local",
        attribution: str = "",
    ) -> AudioAssetEntry:
        """Copy a verified local audio file into the project and record metadata."""
        resolved_src = source_file.expanduser().resolve()
        if not resolved_src.is_file():
            raise AudioAssetError(f"Audio source file not found: {source_file}")
        ext = resolved_src.suffix.lower()
        if ext not in SUPPORTED_AUDIO_EXTENSIONS:
            raise AudioAssetError(
                f"Unsupported audio format '{ext}' for {resolved_src.name}. "
                f"Supported: {', '.join(sorted(SUPPORTED_AUDIO_EXTENSIONS))}."
            )

        info = probe_audio_file(resolved_src)
        assigned_id = _slugify_asset_id(asset_id or resolved_src.stem)

        dest_dir = project_dir / "audio" / "assets" / kind
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = (dest_dir / f"{assigned_id}{ext}").resolve()
        shutil.copy2(resolved_src, dest_path)

        checksum = compute_sha256(dest_path)
        rel_path = str(dest_path.relative_to(project_dir.resolve()))
        now = utc_now()

        entry = AudioAssetEntry(
            asset_id=assigned_id,
            kind=kind,
            relative_path=rel_path,
            filename=dest_path.name,
            source=source,
            licence=licence,
            attribution=attribution,
            sha256=checksum,
            duration_seconds=info.duration_seconds,
            sample_rate=info.sample_rate,
            channels=info.channels,
            added_at=now,
        )

        library = cls.load_library(project_dir, project_id)
        updated = [a for a in library.assets if a.asset_id != assigned_id]
        updated.append(entry)
        cls.save_library(
            project_dir,
            library.model_copy(update={"updated_at": now, "assets": updated}),
        )
        return entry

    @classmethod
    def resolve_entry(
        cls,
        *,
        project_dir: Path,
        project_id: str,
        asset_id_or_path: str,
    ) -> tuple[AudioAssetEntry, Path]:
        """Resolve an audio asset from the library by ID or relative path and verify SHA-256."""
        library = cls.load_library(project_dir, project_id)
        entry = library.get(asset_id_or_path) or next(
            (a for a in library.assets if a.relative_path == asset_id_or_path),
            None,
        )
        if entry is None:
            raise AudioAssetError(
                f"Audio asset '{asset_id_or_path}' not found in {AUDIO_ASSET_LIBRARY_FILENAME}."
            )
        target = (project_dir / entry.relative_path).resolve()
        try:
            target.relative_to(project_dir.resolve())
        except ValueError as exc:
            raise AudioAssetError(f"Audio asset path escapes project: {entry.relative_path}") from exc
        if not target.is_file():
            raise AudioAssetError(f"Audio asset file missing on disk: {target}")
        if compute_sha256(target) != entry.sha256:
            raise AudioAssetError(
                f"Audio asset '{entry.asset_id}' SHA-256 mismatch on disk."
            )
        return entry, target
