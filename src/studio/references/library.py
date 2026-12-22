"""Workspace reference library management, SHA-256 staleness tracking, and profile synthesis."""

from __future__ import annotations

import json
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from studio.publishing.approvals import compute_sha256
from studio.references.analyzer import (
    build_deterministic_analysis,
    build_unavailable_url_report,
    merge_agent_analysis,
    render_analysis_markdown,
)
from studio.references.inspector import (
    LocalVideoInspector,
    ReferenceInspectionError,
    ensure_confined_path,
)
from studio.references.models import (
    REFERENCE_ANALYSIS_SCHEMA_VERSION,
    REFERENCE_ANALYZER_VERSION,
    ReferenceAnalysisReport,
    ReferenceAnalysisStatus,
    ReferenceEntry,
    ReferenceManifest,
    ReferenceSourceType,
    ReferenceStyleProfile,
)
from studio.schemas import utc_now

MANIFEST_REL = "manifest.json"
README_REL = "README.md"
LIBRARY_SUBDIRS: tuple[str, ...] = (
    "videos",
    "metadata",
    "extracted_frames",
    "transcripts",
    "analyses",
)

LIBRARY_README_CONTENT = """# Beyond the Unknown Studio — Reference Library

Reusable workspace library storing reference video metadata, bounded frame samples,
contact sheets, transcripts (untrusted text), and structured production analyses.

- `manifest.json`: Schema-validated index of registered local and URL references.
- `videos/`: Project-local copies of user-supplied reference videos (original files preserved).
- `metadata/`: Per-reference immutable ingestion metadata snapshots.
- `extracted_frames/`: Bounded representative frame samples and PNG contact sheets.
- `transcripts/`: Optional extracted WAV audio or sanitized transcript text.
- `analyses/`: Validated `reference_analysis.json` and `reference_analysis.md` reports.

Reference material guides pacing, atmosphere, transitions, and visual direction—it is never
a source of footage, scripts, or branding to copy.
"""


class ReferenceNotFoundError(ReferenceInspectionError):
    """Raised when a reference_id is absent from references/manifest.json."""


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return (cleaned[:36] or "ref").strip("-")


class ReferenceLibrary:
    """Manages references/ manifest, local video ingestion, analysis, and style profiles."""

    def __init__(self, *, references_dir: Path) -> None:
        self.references_dir = references_dir.resolve()
        self.inspector = LocalVideoInspector(references_dir=self.references_dir)

    def ensure_structure(self) -> None:
        """Create workspace reference library folders and README if absent."""
        self.references_dir.mkdir(parents=True, exist_ok=True)
        for sub in LIBRARY_SUBDIRS:
            (self.references_dir / sub).mkdir(parents=True, exist_ok=True)
        readme = self.references_dir / README_REL
        if not readme.exists():
            _atomic_write(readme, LIBRARY_README_CONTENT)
        manifest_path = self.references_dir / MANIFEST_REL
        if not manifest_path.exists():
            self.save_manifest(ReferenceManifest())

    def load_manifest(self) -> ReferenceManifest:
        """Load and validate references/manifest.json."""
        manifest_path = self.references_dir / MANIFEST_REL
        if not manifest_path.is_file():
            return ReferenceManifest()
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        return ReferenceManifest.model_validate(payload)

    def save_manifest(self, manifest: ReferenceManifest) -> Path:
        """Persist references/manifest.json atomically."""
        self.references_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = self.references_dir / MANIFEST_REL
        updated = manifest.model_copy(update={"updated_at": utc_now()})
        _atomic_write(manifest_path, updated.model_dump_json(indent=2) + "\n")
        return manifest_path

    def _allocate_ref_id(self, title: str, existing_ids: set[str]) -> str:
        base = _slugify(title)
        for _ in range(32):
            cand = f"ref-{base}-{uuid.uuid4().hex[:6]}"
            if cand not in existing_ids:
                return cand
        raise ReferenceInspectionError("Failed to allocate unique reference_id.")

    def add_reference(
        self,
        *,
        source: str,
        title: str | None = None,
        user_notes: str = "",
        rights_notes: str = "",
    ) -> ReferenceEntry:
        """Register a local video file (copied safely into references/videos/) or a remote URL."""
        self.ensure_structure()
        manifest = self.load_manifest()
        existing_ids = {r.reference_id for r in manifest.references}

        trimmed = source.strip()
        lowered = trimmed.lower()
        now = utc_now()

        if lowered.startswith(("http://", "https://")):
            resolved_title = (title or trimmed.rsplit("/", 1)[-1] or "Remote Reference").strip()
            ref_id = self._allocate_ref_id(resolved_title, existing_ids)
            entry = ReferenceEntry(
                reference_id=ref_id,
                title=resolved_title,
                source_type=ReferenceSourceType.URL,
                source_url=trimmed,
                date_added=now,
                analysis_status=ReferenceAnalysisStatus.UNAVAILABLE_URL,
                user_notes=user_notes.strip(),
                rights_notes=rights_notes.strip(),
            )
        else:
            src_path = Path(trimmed).expanduser().resolve()
            probe = self.inspector.validate_video_file(src_path)
            resolved_title = (title or src_path.stem.replace("_", " ").replace("-", " ")).strip()
            ref_id = self._allocate_ref_id(resolved_title, existing_ids)

            dest_video = ensure_confined_path(
                self.references_dir,
                self.references_dir / "videos" / f"{ref_id}{src_path.suffix.lower()}",
            )
            shutil.copy2(src_path, dest_video)

            streams = probe.raw.get("streams", [])
            has_audio = any(s.get("codec_type") == "audio" for s in streams)
            file_sha = compute_sha256(dest_video)

            entry = ReferenceEntry(
                reference_id=ref_id,
                title=resolved_title,
                source_type=ReferenceSourceType.LOCAL_FILE,
                original_local_path=str(src_path),
                library_video_path=str(dest_video.relative_to(self.references_dir)),
                duration_seconds=round(probe.duration_seconds, 3),
                width=probe.width,
                height=probe.height,
                fps=round(probe.fps, 3),
                has_audio=has_audio,
                file_size_bytes=probe.size_bytes,
                sha256=file_sha,
                date_added=now,
                analysis_status=ReferenceAnalysisStatus.PENDING,
                user_notes=user_notes.strip(),
                rights_notes=rights_notes.strip(),
            )

        meta_file = ensure_confined_path(
            self.references_dir,
            self.references_dir / "metadata" / f"{entry.reference_id}.json",
        )
        _atomic_write(meta_file, entry.model_dump_json(indent=2) + "\n")

        new_manifest = manifest.model_copy(update={"references": [*manifest.references, entry]})
        self.save_manifest(new_manifest)
        return entry

    def _refresh_entry_staleness(self, entry: ReferenceEntry) -> tuple[ReferenceEntry, bool]:
        """Detect video hash drift or analyzer/schema version changes."""
        changed = False
        if entry.source_type == ReferenceSourceType.LOCAL_FILE and entry.library_video_path:
            video_path = ensure_confined_path(
                self.references_dir,
                self.references_dir / entry.library_video_path,
            )
            if video_path.is_file():
                live_sha = compute_sha256(video_path)
                if entry.sha256 != live_sha:
                    new_status = (
                        ReferenceAnalysisStatus.STALE
                        if entry.analysis_status == ReferenceAnalysisStatus.ANALYZED
                        else entry.analysis_status
                    )
                    entry = entry.model_copy(update={"sha256": live_sha, "analysis_status": new_status})
                    changed = True

        if entry.analysis_status == ReferenceAnalysisStatus.ANALYZED:
            if (
                entry.analysis_version != REFERENCE_ANALYZER_VERSION
                or entry.analysis_schema_version != REFERENCE_ANALYSIS_SCHEMA_VERSION
            ):
                entry = entry.model_copy(update={"analysis_status": ReferenceAnalysisStatus.STALE})
                changed = True
            elif entry.analysis_json_path:
                analysis_file = ensure_confined_path(
                    self.references_dir,
                    self.references_dir / entry.analysis_json_path,
                )
                if not analysis_file.is_file():
                    entry = entry.model_copy(update={"analysis_status": ReferenceAnalysisStatus.STALE})
                    changed = True
                else:
                    report = ReferenceAnalysisReport.model_validate(
                        json.loads(analysis_file.read_text(encoding="utf-8"))
                    )
                    if entry.sha256 and report.source_sha256 != entry.sha256:
                        entry = entry.model_copy(update={"analysis_status": ReferenceAnalysisStatus.STALE})
                        changed = True

        return entry, changed

    def list_references(self) -> list[ReferenceEntry]:
        """List all registered references after refreshing staleness flags."""
        manifest = self.load_manifest()
        refreshed: list[ReferenceEntry] = []
        any_changed = False
        for entry in manifest.references:
            upd, chg = self._refresh_entry_staleness(entry)
            refreshed.append(upd)
            any_changed = any_changed or chg
        if any_changed:
            self.save_manifest(manifest.model_copy(update={"references": refreshed}))
        return refreshed

    def inspect_reference(self, reference_id: str) -> ReferenceEntry:
        """Fetch one reference entry and refresh its file-hash/analysis staleness state."""
        manifest = self.load_manifest()
        updated_list: list[ReferenceEntry] = []
        found: ReferenceEntry | None = None
        any_changed = False
        for entry in manifest.references:
            if entry.reference_id == reference_id:
                upd, chg = self._refresh_entry_staleness(entry)
                found = upd
                updated_list.append(upd)
                any_changed = any_changed or chg
            else:
                updated_list.append(entry)
        if found is None:
            raise ReferenceNotFoundError(f"Reference '{reference_id}' not found in reference library.")
        if any_changed:
            self.save_manifest(manifest.model_copy(update={"references": updated_list}))
        return found

    def _update_entry(self, updated_entry: ReferenceEntry) -> None:
        manifest = self.load_manifest()
        new_list = [
            updated_entry if r.reference_id == updated_entry.reference_id else r
            for r in manifest.references
        ]
        self.save_manifest(manifest.model_copy(update={"references": new_list}))

    def analyze_reference(
        self,
        reference_id: str,
        *,
        max_frames: int = 6,
        extract_audio: bool = False,
        transcript_file: Path | None = None,
        agent_analysis_payload: dict[str, Any] | None = None,
    ) -> tuple[ReferenceEntry, ReferenceAnalysisReport]:
        """Inspect video (or URL limitation) and persist JSON + Markdown analysis reports."""
        entry = self.inspect_reference(reference_id)

        if entry.source_type == ReferenceSourceType.URL:
            report = build_unavailable_url_report(entry)
            status = ReferenceAnalysisStatus.UNAVAILABLE_URL
        else:
            if not entry.library_video_path:
                raise ReferenceInspectionError(
                    f"Reference '{reference_id}' has no local library_video_path."
                )
            video_path = ensure_confined_path(
                self.references_dir,
                self.references_dir / entry.library_video_path,
            )
            facts = self.inspector.inspect(
                reference_id=reference_id,
                video_path=video_path,
                max_frames=max_frames,
                extract_audio=extract_audio,
                transcript_source=transcript_file,
            )
            report = build_deterministic_analysis(entry=entry, facts=facts)
            if agent_analysis_payload is not None:
                report = merge_agent_analysis(
                    base_report=report,
                    agent_payload=agent_analysis_payload,
                )
            status = ReferenceAnalysisStatus.ANALYZED

        analysis_dir = ensure_confined_path(
            self.references_dir,
            self.references_dir / "analyses" / reference_id,
        )
        analysis_dir.mkdir(parents=True, exist_ok=True)
        json_path = analysis_dir / "reference_analysis.json"
        md_path = analysis_dir / "reference_analysis.md"

        _atomic_write(json_path, report.model_dump_json(indent=2) + "\n")
        _atomic_write(md_path, render_analysis_markdown(entry=entry, report=report))

        analysis_sha = compute_sha256(json_path)
        updated_entry = entry.model_copy(
            update={
                "sha256": report.source_sha256 or entry.sha256,
                "analysis_status": status,
                "analysis_version": report.analyzer_version,
                "analysis_schema_version": report.analysis_schema_version,
                "analysis_json_path": str(json_path.relative_to(self.references_dir)),
                "analysis_markdown_path": str(md_path.relative_to(self.references_dir)),
                "analysis_sha256": analysis_sha,
            }
        )
        self._update_entry(updated_entry)
        return updated_entry, report

    def load_report(self, reference_id: str) -> tuple[ReferenceEntry, ReferenceAnalysisReport, str]:
        """Load validated ReferenceAnalysisReport and Markdown text for an analyzed reference."""
        entry = self.inspect_reference(reference_id)
        if not entry.analysis_json_path:
            raise ReferenceInspectionError(
                f"Reference '{reference_id}' has not been analyzed yet. "
                f"Run 'studio reference analyze {reference_id}'."
            )
        json_path = ensure_confined_path(
            self.references_dir,
            self.references_dir / entry.analysis_json_path,
        )
        if not json_path.is_file():
            raise ReferenceInspectionError(f"Missing analysis JSON file: {json_path}")
        report = ReferenceAnalysisReport.model_validate(
            json.loads(json_path.read_text(encoding="utf-8"))
        )
        md_text = ""
        if entry.analysis_markdown_path:
            md_path = ensure_confined_path(
                self.references_dir,
                self.references_dir / entry.analysis_markdown_path,
            )
            if md_path.is_file():
                md_text = md_path.read_text(encoding="utf-8")
        return entry, report, md_text

    def attach_to_project(self, *, project_id: str, reference_id: str) -> ReferenceEntry:
        """Associate `reference_id` with `project_id` in references/manifest.json."""
        entry = self.inspect_reference(reference_id)
        if project_id not in entry.associated_projects:
            entry = entry.model_copy(
                update={"associated_projects": [*entry.associated_projects, project_id]}
            )
            self._update_entry(entry)
        return entry

    def build_style_profile(
        self,
        *,
        project_id: str,
        original_prompt: str,
        reference_ids: list[str],
        excluded_characteristics: list[str] | None = None,
        user_preferences: list[str] | None = None,
        overrides: dict[str, Any] | None = None,
        affects_script: bool = False,
    ) -> ReferenceStyleProfile:
        """Aggregate multiple analyzed references into a coherent, conflict-resolved ReferenceStyleProfile."""
        if not reference_ids:
            raise ReferenceInspectionError("At least one reference_id is required to build a profile.")

        entries_and_reports: list[tuple[ReferenceEntry, ReferenceAnalysisReport]] = []
        ref_hashes: dict[str, str] = {}

        for rid in reference_ids:
            entry = self.inspect_reference(rid)
            if entry.analysis_status in (
                ReferenceAnalysisStatus.PENDING,
                ReferenceAnalysisStatus.STALE,
            ):
                entry, report = self.analyze_reference(rid)
            else:
                entry, report, _ = self.load_report(rid)
            if not report.source_inspectable:
                raise ReferenceInspectionError(
                    f"Reference '{rid}' is not locally inspectable ({'; '.join(report.inspection_limitations)})."
                )
            if project_id not in entry.associated_projects:
                entry = self.attach_to_project(project_id=project_id, reference_id=rid)
            entries_and_reports.append((entry, report))
            if entry.analysis_sha256:
                ref_hashes[rid] = entry.analysis_sha256

        # Collect factual observations, palettes, shot cadences, transitions, & detect conflicts
        observations: list[str] = []
        interpretations: list[str] = []
        feasibility_notes: list[str] = []
        combined_palette: list[str] = []
        transitions: list[str] = []
        shot_averages: list[float] = []
        lighting_labels: list[str] = []
        audio_presences: list[bool] = []
        conflicts: list[str] = []

        for entry, report in entries_and_reports:
            if report.pacing.average_shot_duration_seconds is not None:
                shot_averages.append(report.pacing.average_shot_duration_seconds)
            lighting_labels.append(report.visual_language.lighting_characteristics)
            if report.audio_design.audio_present is not None:
                audio_presences.append(report.audio_design.audio_present)
            for hex_color in report.visual_language.color_palette:
                if hex_color not in combined_palette:
                    combined_palette.append(hex_color)
            for tr in report.editing_transitions.transition_types:
                if tr not in transitions:
                    transitions.append(tr)
            for ch in report.characteristics:
                line = f"[{entry.reference_id}] {ch.characteristic}: {ch.description}"
                if ch.kind == "observation":
                    observations.append(line)
                else:
                    interpretations.append(line)
            for fmap in report.feasibility_mappings:
                feasibility_notes.append(
                    f"[{fmap.classification.value}] {fmap.technique} ({fmap.studio_capability})"
                )

        # Conflict detection across multiple references
        if shot_averages and (max(shot_averages) - min(shot_averages)) > 1.5:
            conflicts.append(
                f"Pacing conflict across references ({min(shot_averages):.2f}s vs {max(shot_averages):.2f}s/shot): "
                f"resolved toward target ~{(sum(shot_averages) / len(shot_averages)):.2f}s/scene aligned with prompt."
            )
        if len(set(lighting_labels)) > 1:
            conflicts.append(
                f"Lighting contrast conflict across references ({'; '.join(sorted(set(lighting_labels)))}): "
                f"resolved using primary preference / prompt direction ('{original_prompt[:80]}')."
            )
        if len(set(audio_presences)) > 1:
            conflicts.append(
                "Audio-stream presence differs across references; studio preserves Stage 3 narration + ducked music."
            )

        avg_shot_s = round(sum(shot_averages) / len(shot_averages), 2) if shot_averages else 3.0
        primary_lighting = lighting_labels[0] if lighting_labels else "High-contrast atmospheric lighting"
        palette_str = ", ".join(combined_palette[:6]) if combined_palette else "#0B1020, #38BDF8"

        user_prefs = list(user_preferences or [])
        if original_prompt.strip():
            user_prefs.insert(0, f"Original prompt intent: {original_prompt.strip()}")

        profile_data: dict[str, Any] = {
            "project_id": project_id,
            "reference_ids": list(dict.fromkeys(reference_ids)),
            "reference_analysis_hashes": ref_hashes,
            "desired_pacing": f"Target ~{max(1.5, min(5.5, avg_shot_s)):.2f}s visual beat cadence.",
            "narrative_structure": "Original hook -> factual setup -> escalation -> concise conclusion/reveal.",
            "visual_direction": f"Adapted atmospheric visual direction honoring prompt; palette {palette_str}.",
            "color_and_lighting": f"{primary_lighting}; palette [{palette_str}].",
            "typography": "High-contrast mobile-safe vertical typography derived cleanly for 1080x1920.",
            "transition_preferences": transitions or ["fade", "crossfade"],
            "audio_direction": "Original Edge TTS/Kokoro narration with ducked music bed and transition SFX.",
            "hook_and_reveal_strategy": "Immediate 0-3s hook leading to evidence-backed reveal.",
            "editing_rhythm": f"Steady beat progression (~{avg_shot_s:.2f}s average shot cadence).",
            "production_constraints": [
                "Use only supported Stage 2 scene types and deterministic animations.",
                "Never copy reference footage, dialogue, branding, or scene order verbatim.",
            ],
            "selected_characteristics": [c[:140] for c in observations[:8]],
            "excluded_characteristics": list(excluded_characteristics or []),
            "adaptation_guidance": [
                "Translate measured palette, contrast, and cadence into original studio scenes.",
            ],
            "direct_observations": observations,
            "user_preferences": user_prefs,
            "agent_interpretations": interpretations,
            "studio_feasibility_constraints": list(dict.fromkeys(feasibility_notes)),
            "resolved_conflicts": conflicts,
            "affects_script": affects_script,
            "created_at": utc_now(),
        }
        if overrides:
            profile_data.update(overrides)
            profile_data["project_id"] = project_id
            profile_data["reference_ids"] = list(dict.fromkeys(reference_ids))
            profile_data["reference_analysis_hashes"] = ref_hashes

        return ReferenceStyleProfile.model_validate(profile_data)
