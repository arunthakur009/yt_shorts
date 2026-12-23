---
name: project-management
description: Project initialization, validation, lifecycle transitions, artifact integrity, and failure recovery.
---

# Project Management Skill

Use this skill to manage project state reliably through the `studio` CLI and Python API without leaving `project.yaml`, `project_manifest.json`, and SQLite out of sync.

## Standard Operations

- **Initialize**: `studio create "<prompt>" [--json]` or `studio create --prompt-file <file> [--template cinematic|documentary|educational]`
- **Creative Agent Operations**: See `.agents/skills/creative-intelligence/SKILL.md` (`studio creative ...`, `studio inspect-creative --json`, `studio revise --json`)
- **List & Inspect**: `studio list [--json]`, `studio show <project-id> [--json]`, `studio status <project-id> [--json]`
- **Validate**: `studio validate <project-id> [--json]` (exits non-zero on missing files, schema errors, asset checksum drift, approval invalidation, or SQLite mismatch)
- **Environment check**: `studio doctor [--json]`

## Lifecycle & Recovery Rules

1. Project files on disk are the source of truth for creative content; SQLite (`state/studio.db`) is the searchable registry and lifecycle index.
2. Never edit `project.yaml` status manually to skip stages. Use `LifecycleManager.transition()` so completion evidence is verified and `stage_history` is preserved.
3. On stage failure, call `LifecycleManager.fail_stage(project_id=..., error_message=...)` to record the failed stage and diagnostic error.
4. To recover, fix the underlying artifact issue and call `LifecycleManager.resume_project(project_id=...)`, which returns the project to the failed stage without losing prior history.
5. `review` is the normal end point: the user exports files from `renders/` and uploads them manually. The optional `studio youtube` add-on (`docs/youtube-upload.md`) is used only when the user asks for it, and its `approve`, `upload`, `publish`, and `schedule` confirmations are always the user's to give.
6. Register produced files in `assets/asset_manifest.json` with SHA-256 checksums and exact byte sizes. If an approved video or metadata file changes, `ApprovalManager.reconcile_approvals()` automatically invalidates stale approvals.
