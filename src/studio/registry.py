"""Persistent SQLite project registry and lifecycle index."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator

import yaml

from studio.config import CONFIG_VERSION, PROJECT_CONFIG_FILENAME, PROJECT_MANIFEST_FILENAME
from studio.schemas import LifecycleStage, ProjectConfig, ProjectManifest, utc_now

MIGRATIONS: tuple[tuple[int, str, tuple[str, ...]], ...] = (
    (
        1,
        "initial_projects_and_lifecycle",
        (
            """
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                project_dir TEXT NOT NULL UNIQUE,
                format TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                lifecycle_status TEXT NOT NULL,
                failed_stage TEXT,
                config_version TEXT NOT NULL,
                manifest_path TEXT NOT NULL
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_projects_status
            ON projects (lifecycle_status)
            """,
            """
            CREATE TABLE IF NOT EXISTS lifecycle_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                timestamp TEXT NOT NULL,
                from_stage TEXT,
                to_stage TEXT NOT NULL,
                event_type TEXT NOT NULL,
                notes TEXT,
                error_message TEXT
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_lifecycle_events_project
            ON lifecycle_events (project_id, id)
            """,
        ),
    ),
    (
        2,
        "youtube_publications_history",
        (
            """
            CREATE TABLE IF NOT EXISTS youtube_publications (
                attempt_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                render_version TEXT NOT NULL,
                video_path TEXT NOT NULL,
                video_checksum TEXT NOT NULL,
                metadata_checksum TEXT NOT NULL,
                metadata_snapshot TEXT NOT NULL,
                channel_id TEXT,
                channel_title TEXT,
                youtube_video_id TEXT,
                youtube_url TEXT,
                privacy_status TEXT NOT NULL,
                upload_state TEXT NOT NULL,
                session_uri TEXT,
                bytes_uploaded INTEGER NOT NULL DEFAULT 0,
                total_bytes INTEGER NOT NULL DEFAULT 0,
                verification_state TEXT NOT NULL DEFAULT 'pending',
                scheduled_publish_at TEXT,
                approval_ids_json TEXT NOT NULL DEFAULT '[]',
                retry_count INTEGER NOT NULL DEFAULT 0,
                error_message TEXT,
                started_at TEXT NOT NULL,
                completed_at TEXT,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_youtube_publications_project
            ON youtube_publications (project_id, started_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_youtube_publications_checksum
            ON youtube_publications (project_id, video_checksum)
            """,
        ),
    ),
)


class RegistryError(Exception):
    """Base exception for SQLite project registry errors."""


class ProjectNotFoundError(RegistryError):
    """Raised when a project ID is not registered."""


class ProjectAlreadyExistsError(RegistryError):
    """Raised when attempting to register a duplicate project ID or directory."""


@dataclass(frozen=True)
class ProjectRecord:
    """Registered project summary row stored in SQLite."""

    id: str
    title: str
    project_dir: Path
    format: str
    created_at: datetime
    updated_at: datetime
    lifecycle_status: LifecycleStage
    failed_stage: LifecycleStage | None
    config_version: str
    manifest_path: Path

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "ProjectRecord":
        """Construct a ProjectRecord from a SQLite Row."""
        failed_raw = row["failed_stage"]
        return cls(
            id=row["id"],
            title=row["title"],
            project_dir=Path(row["project_dir"]),
            format=row["format"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            lifecycle_status=LifecycleStage(row["lifecycle_status"]),
            failed_stage=LifecycleStage(failed_raw) if failed_raw else None,
            config_version=row["config_version"],
            manifest_path=Path(row["manifest_path"]),
        )


@dataclass(frozen=True)
class LifecycleEventRecord:
    """Stored lifecycle event row from SQLite."""

    id: int
    project_id: str
    timestamp: datetime
    from_stage: LifecycleStage | None
    to_stage: LifecycleStage
    event_type: str
    notes: str | None
    error_message: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "LifecycleEventRecord":
        """Construct a LifecycleEventRecord from a SQLite Row."""
        from_raw = row["from_stage"]
        return cls(
            id=row["id"],
            project_id=row["project_id"],
            timestamp=datetime.fromisoformat(row["timestamp"]),
            from_stage=LifecycleStage(from_raw) if from_raw else None,
            to_stage=LifecycleStage(row["to_stage"]),
            event_type=row["event_type"],
            notes=row["notes"],
            error_message=row["error_message"],
        )


class ProjectRegistry:
    """Transactional SQLite registry for studio projects and lifecycle events."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.expanduser().resolve()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("BEGIN")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def initialize(self) -> int:
        """Create schema tables and apply pending migrations safely."""
        with self._transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                )
                """
            )
            applied_rows = conn.execute(
                "SELECT version FROM schema_migrations"
            ).fetchall()
            applied = {int(row["version"]) for row in applied_rows}

            for version, name, statements in MIGRATIONS:
                if version in applied:
                    continue
                for statement in statements:
                    conn.execute(statement)
                conn.execute(
                    """
                    INSERT INTO schema_migrations (version, name, applied_at)
                    VALUES (?, ?, ?)
                    """,
                    (version, name, utc_now().isoformat()),
                )

            latest = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations"
            ).fetchone()
            return int(latest["version"]) if latest else 0

    def get_schema_version(self) -> int:
        """Return the highest applied database migration version."""
        self.initialize()
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations"
            ).fetchone()
            return int(row["version"]) if row else 0

    def project_exists(self, project_id: str) -> bool:
        """Return True if a project ID is already present in the registry."""
        self.initialize()
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM projects WHERE id = ?",
                (project_id,),
            ).fetchone()
            return row is not None

    def register_project(
        self,
        *,
        manifest: ProjectManifest,
        project_dir: Path,
        manifest_path: Path,
    ) -> ProjectRecord:
        """Insert a new project and its initial lifecycle event atomically."""
        self.initialize()
        resolved_dir = project_dir.expanduser().resolve()
        resolved_manifest = manifest_path.expanduser().resolve()
        try:
            with self._transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO projects (
                        id, title, project_dir, format, created_at, updated_at,
                        lifecycle_status, failed_stage, config_version, manifest_path
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        manifest.project_id,
                        manifest.title,
                        str(resolved_dir),
                        manifest.format.value,
                        manifest.created_at.isoformat(),
                        manifest.updated_at.isoformat(),
                        manifest.lifecycle_status.value,
                        manifest.failed_stage.value if manifest.failed_stage else None,
                        manifest.config_version or CONFIG_VERSION,
                        str(resolved_manifest),
                    ),
                )
                for entry in manifest.stage_history:
                    conn.execute(
                        """
                        INSERT INTO lifecycle_events (
                            project_id, timestamp, from_stage, to_stage,
                            event_type, notes, error_message
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            manifest.project_id,
                            entry.timestamp.isoformat(),
                            entry.from_stage.value if entry.from_stage else None,
                            entry.to_stage.value,
                            entry.event_type,
                            entry.notes,
                            entry.error_message,
                        ),
                    )
                row = conn.execute(
                    "SELECT * FROM projects WHERE id = ?",
                    (manifest.project_id,),
                ).fetchone()
                return ProjectRecord.from_row(row)
        except sqlite3.IntegrityError as exc:
            raise ProjectAlreadyExistsError(
                f"Project '{manifest.project_id}' or directory '{resolved_dir}' is already registered."
            ) from exc

    def get_project(self, project_id: str) -> ProjectRecord:
        """Fetch a single registered project by ID."""
        self.initialize()
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?",
                (project_id,),
            ).fetchone()
            if row is None:
                raise ProjectNotFoundError(f"Project '{project_id}' not found in registry.")
            return ProjectRecord.from_row(row)

    def list_projects(
        self,
        *,
        status: LifecycleStage | None = None,
    ) -> list[ProjectRecord]:
        """List registered projects ordered by creation time descending."""
        self.initialize()
        with self._transaction() as conn:
            if status is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM projects
                    WHERE lifecycle_status = ?
                    ORDER BY created_at DESC, id ASC
                    """,
                    (status.value,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM projects ORDER BY created_at DESC, id ASC"
                ).fetchall()
            return [ProjectRecord.from_row(row) for row in rows]

    def update_lifecycle(
        self,
        *,
        project_id: str,
        lifecycle_status: LifecycleStage,
        failed_stage: LifecycleStage | None,
        updated_at: datetime,
        from_stage: LifecycleStage | None,
        event_type: str,
        notes: str | None = None,
        error_message: str | None = None,
    ) -> ProjectRecord:
        """Update a project's lifecycle status and append a lifecycle event atomically."""
        self.initialize()
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE projects
                SET lifecycle_status = ?, failed_stage = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    lifecycle_status.value,
                    failed_stage.value if failed_stage else None,
                    updated_at.isoformat(),
                    project_id,
                ),
            )
            if cursor.rowcount == 0:
                raise ProjectNotFoundError(f"Project '{project_id}' not found in registry.")
            conn.execute(
                """
                INSERT INTO lifecycle_events (
                    project_id, timestamp, from_stage, to_stage,
                    event_type, notes, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_id,
                    updated_at.isoformat(),
                    from_stage.value if from_stage else None,
                    lifecycle_status.value,
                    event_type,
                    notes,
                    error_message,
                ),
            )
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?",
                (project_id,),
            ).fetchone()
            return ProjectRecord.from_row(row)

    def get_lifecycle_history(self, project_id: str) -> list[LifecycleEventRecord]:
        """Return chronological lifecycle events for a project."""
        self.initialize()
        with self._transaction() as conn:
            exists = conn.execute(
                "SELECT 1 FROM projects WHERE id = ?",
                (project_id,),
            ).fetchone()
            if exists is None:
                raise ProjectNotFoundError(f"Project '{project_id}' not found in registry.")
            rows = conn.execute(
                """
                SELECT * FROM lifecycle_events
                WHERE project_id = ?
                ORDER BY id ASC
                """,
                (project_id,),
            ).fetchall()
            return [LifecycleEventRecord.from_row(row) for row in rows]

    def verify_consistency(self, project_id: str) -> list[str]:
        """Verify that the SQLite record matches the project's on-disk files."""
        issues: list[str] = []
        record = self.get_project(project_id)

        if not record.project_dir.is_dir():
            issues.append(f"Registered project directory does not exist: {record.project_dir}")
            return issues

        if not record.manifest_path.is_file():
            issues.append(f"Registered manifest file is missing: {record.manifest_path}")
        else:
            try:
                manifest = ProjectManifest.model_validate(
                    json.loads(record.manifest_path.read_text(encoding="utf-8"))
                )
                if manifest.project_id != record.id:
                    issues.append(
                        f"Manifest project_id '{manifest.project_id}' != registry id '{record.id}'."
                    )
                if manifest.lifecycle_status != record.lifecycle_status:
                    issues.append(
                        f"Manifest status '{manifest.lifecycle_status.value}' != registry status '{record.lifecycle_status.value}'."
                    )
                if manifest.title != record.title:
                    issues.append(
                        f"Manifest title '{manifest.title}' != registry title '{record.title}'."
                    )
            except Exception as exc:
                issues.append(f"Manifest parse/validation error: {exc}")

        config_path = record.project_dir / PROJECT_CONFIG_FILENAME
        if not config_path.is_file():
            issues.append(f"Project config file is missing: {config_path}")
        else:
            try:
                config = ProjectConfig.model_validate(
                    yaml.safe_load(config_path.read_text(encoding="utf-8"))
                )
                if config.project.id != record.id:
                    issues.append(
                        f"Config project.id '{config.project.id}' != registry id '{record.id}'."
                    )
                if config.project.status != record.lifecycle_status:
                    issues.append(
                        f"Config project.status '{config.project.status.value}' != registry status '{record.lifecycle_status.value}'."
                    )
            except Exception as exc:
                issues.append(f"Config parse/validation error: {exc}")

        return issues

    def sync_project_from_disk(self, project_dir: Path) -> ProjectRecord:
        """Synchronize or register a project directly from its on-disk manifest."""
        resolved_dir = project_dir.expanduser().resolve()
        manifest_path = resolved_dir / PROJECT_MANIFEST_FILENAME
        if not manifest_path.is_file():
            raise RegistryError(f"Manifest file not found: {manifest_path}")
        manifest = ProjectManifest.model_validate(
            json.loads(manifest_path.read_text(encoding="utf-8"))
        )
        self.initialize()
        with self._transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM projects WHERE id = ?",
                (manifest.project_id,),
            ).fetchone()
            if existing is None:
                return self._insert_in_open_conn(conn, manifest, resolved_dir, manifest_path)
            conn.execute(
                """
                UPDATE projects
                SET title = ?, project_dir = ?, format = ?, updated_at = ?,
                    lifecycle_status = ?, failed_stage = ?, config_version = ?, manifest_path = ?
                WHERE id = ?
                """,
                (
                    manifest.title,
                    str(resolved_dir),
                    manifest.format.value,
                    manifest.updated_at.isoformat(),
                    manifest.lifecycle_status.value,
                    manifest.failed_stage.value if manifest.failed_stage else None,
                    manifest.config_version,
                    str(manifest_path),
                    manifest.project_id,
                ),
            )
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?",
                (manifest.project_id,),
            ).fetchone()
            return ProjectRecord.from_row(row)

    @staticmethod
    def _insert_in_open_conn(
        conn: sqlite3.Connection,
        manifest: ProjectManifest,
        resolved_dir: Path,
        manifest_path: Path,
    ) -> ProjectRecord:
        conn.execute(
            """
            INSERT INTO projects (
                id, title, project_dir, format, created_at, updated_at,
                lifecycle_status, failed_stage, config_version, manifest_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                manifest.project_id,
                manifest.title,
                str(resolved_dir),
                manifest.format.value,
                manifest.created_at.isoformat(),
                manifest.updated_at.isoformat(),
                manifest.lifecycle_status.value,
                manifest.failed_stage.value if manifest.failed_stage else None,
                manifest.config_version,
                str(manifest_path),
            ),
        )
        for entry in manifest.stage_history:
            conn.execute(
                """
                INSERT INTO lifecycle_events (
                    project_id, timestamp, from_stage, to_stage,
                    event_type, notes, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    manifest.project_id,
                    entry.timestamp.isoformat(),
                    entry.from_stage.value if entry.from_stage else None,
                    entry.to_stage.value,
                    entry.event_type,
                    entry.notes,
                    entry.error_message,
                ),
            )
        row = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (manifest.project_id,),
        ).fetchone()
        return ProjectRecord.from_row(row)

    def record_youtube_publication(self, row_data: dict[str, object]) -> None:
        """Insert a new YouTube publication attempt record transactionally."""
        self.initialize()
        # Rows hold resumable session URIs, which are write-capable secrets.
        self.db_path.chmod(0o600)
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT INTO youtube_publications (
                    attempt_id, project_id, render_version, video_path, video_checksum,
                    metadata_checksum, metadata_snapshot, channel_id, channel_title,
                    youtube_video_id, youtube_url, privacy_status, upload_state,
                    session_uri, bytes_uploaded, total_bytes, verification_state,
                    scheduled_publish_at, approval_ids_json, retry_count,
                    error_message, started_at, completed_at, updated_at
                ) VALUES (
                    :attempt_id, :project_id, :render_version, :video_path, :video_checksum,
                    :metadata_checksum, :metadata_snapshot, :channel_id, :channel_title,
                    :youtube_video_id, :youtube_url, :privacy_status, :upload_state,
                    :session_uri, :bytes_uploaded, :total_bytes, :verification_state,
                    :scheduled_publish_at, :approval_ids_json, :retry_count,
                    :error_message, :started_at, :completed_at, :updated_at
                )
                """,
                row_data,
            )

    def update_youtube_publication(
        self, attempt_id: str, updates: dict[str, object]
    ) -> None:
        """Update columns on an existing YouTube publication attempt record."""
        if not updates:
            return
        allowed = {
            "channel_id",
            "channel_title",
            "youtube_video_id",
            "youtube_url",
            "privacy_status",
            "upload_state",
            "session_uri",
            "bytes_uploaded",
            "total_bytes",
            "verification_state",
            "scheduled_publish_at",
            "approval_ids_json",
            "retry_count",
            "error_message",
            "completed_at",
            "updated_at",
            "metadata_snapshot",
            "metadata_checksum",
        }
        bad_cols = set(updates) - allowed
        if bad_cols:
            raise RegistryError(f"Unsupported publication update columns: {sorted(bad_cols)}")
        self.initialize()
        set_clause = ", ".join(f"{col} = :{col}" for col in updates)
        params = dict(updates)
        params["attempt_id"] = attempt_id
        with self._transaction() as conn:
            cursor = conn.execute(
                f"UPDATE youtube_publications SET {set_clause} WHERE attempt_id = :attempt_id",
                params,
            )
            if cursor.rowcount == 0:
                raise RegistryError(f"YouTube publication attempt '{attempt_id}' not found.")

    def list_youtube_publications(self, project_id: str) -> list[dict[str, object]]:
        """Return all YouTube publication attempts for a project ordered oldest-first."""
        self.initialize()
        with self._transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM youtube_publications
                WHERE project_id = ?
                ORDER BY started_at ASC, rowid ASC
                """,
                (project_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_youtube_publication(self, attempt_id: str) -> dict[str, object] | None:
        """Return one YouTube publication attempt row or None."""
        self.initialize()
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM youtube_publications WHERE attempt_id = ?",
                (attempt_id,),
            ).fetchone()
            return dict(row) if row is not None else None
