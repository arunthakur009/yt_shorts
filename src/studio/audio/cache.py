"""Persistent segment-level narration cache with SHA-256 integrity checks."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pydantic import Field

from studio.audio.models import PronunciationOverride, SegmentSynthesisResult
from studio.publishing.approvals import compute_sha256
from studio.schemas.common import StrictModel

CACHE_DIR_REL = "audio/narration/cache"
CACHE_INDEX_FILENAME = "cache_index.json"


class NarrationCacheIndex(StrictModel):
    """Persistent mapping of cache_key -> SegmentSynthesisResult."""

    schema_version: str = "1.0"
    entries: dict[str, SegmentSynthesisResult] = Field(default_factory=dict)


def compute_segment_cache_key(
    *,
    text: str,
    provider: str,
    voice: str,
    language: str,
    speed: float,
    pitch: str,
    volume: float,
    model_version: str,
    pronunciations: list[PronunciationOverride],
    emotion: str | None = None,
    style: str | None = None,
) -> str:
    """Compute deterministic SHA-256 cache key for all relevant synthesis parameters."""
    payload = {
        "text": text,
        "provider": provider,
        "voice": voice,
        "language": language,
        "speed": round(float(speed), 4),
        "pitch": pitch,
        "volume": round(float(volume), 4),
        "model_version": model_version,
        "pronunciations": [
            {"term": p.term, "replacement": p.replacement} for p in pronunciations
        ],
        "emotion": emotion,
        "style": style,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class NarrationCache:
    """Project-local segment audio cache that preserves prior versions."""

    def __init__(self, project_dir: Path) -> None:
        self.project_dir = project_dir.resolve()
        self.cache_dir = self.project_dir / CACHE_DIR_REL
        self.index_path = self.cache_dir / CACHE_INDEX_FILENAME

    def _load_index(self) -> NarrationCacheIndex:
        if not self.index_path.is_file():
            return NarrationCacheIndex()
        try:
            return NarrationCacheIndex.model_validate(
                json.loads(self.index_path.read_text(encoding="utf-8"))
            )
        except Exception:
            return NarrationCacheIndex()

    def _save_index(self, index: NarrationCacheIndex) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.index_path.write_text(
            index.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )

    def target_path_for(self, segment_id: str, cache_key: str, ext: str) -> Path:
        """Return a versioned cache file path without overwriting previous versions."""
        clean_ext = ext.lstrip(".")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        return self.cache_dir / f"{segment_id}_{cache_key[:12]}.{clean_ext}"

    def get(self, cache_key: str) -> SegmentSynthesisResult | None:
        """Return cached synthesis result only if disk file exists and SHA-256 matches."""
        index = self._load_index()
        entry = index.entries.get(cache_key)
        if entry is None:
            return None

        audio_file = self.project_dir / entry.audio_path
        if not audio_file.is_file() or audio_file.stat().st_size == 0:
            return None

        if compute_sha256(audio_file) != entry.checksum:
            return None

        return entry.model_copy(update={"cached": True})

    def put(self, result: SegmentSynthesisResult) -> SegmentSynthesisResult:
        """Record a verified synthesis result in the cache index."""
        index = self._load_index()
        audio_file = self.project_dir / result.audio_path
        if audio_file.is_file():
            checksum = compute_sha256(audio_file)
            result = result.model_copy(update={"checksum": checksum})
        entries = dict(index.entries)
        entries[result.cache_key] = result.model_copy(update={"cached": False})
        self._save_index(NarrationCacheIndex(entries=entries))
        return result
