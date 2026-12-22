---
name: video-production
description: End-to-end production lifecycle and agent interaction rules for Beyond the Unknown Studio.
---

# Video Production Skill

Use this skill when coordinating or advancing a YouTube Short through Beyond the Unknown Studio.

## Authoritative Production Sequence

Projects move strictly through these lifecycle stages:

`draft -> research -> script -> storyboard -> assets -> production -> audio_generation -> rendering -> quality_check -> review -> approved -> published`

- Default format: `youtube_short` (`9:16`, `1080x1920`, `30` FPS, `30-60` seconds).
- Supported visual backends: `code_driven` (default) or `hyperframes`.
- Audio & narration: `studio audio generate <id> --script-file narration.json`, `studio audio mix <id>`, and `studio render <id> --with-audio`.
- Publishing policy: explicit human approval for both `final_video` and `metadata`, defaulting to `private` visibility. Any change to narration, music, SFX, subtitles, or the final audio mix invalidates prior `final_video` approval.

## How Agents Interact with the Studio

Do not invent files outside the project schema or skip stages. Always use the implemented CLI and Python engine (`studio.project.ProjectEngine`, `studio.lifecycle.LifecycleManager`, `studio.publishing.PublishingPolicy`):

1. Verify environment readiness with `studio doctor [--json]`.
2. Initialize a project with `studio create "<prompt>" --json` (agent-assisted mode via `creative-intelligence` skill) or run standalone unattended planning with `studio create-from-prompt "<prompt>"` (requires optional `OPENROUTER_API_KEY`).
3. Inspect state before acting with `studio show <project-id> --json`, `studio status <project-id> --json`, and `studio inspect-creative <project-id> --json`.
4. Store stage outputs in the project's canonical directories (`research/`, `script/`, `storyboard/`, `assets/`, `production/`, `renders/`, `quality/`, `publishing/`).
5. Advance lifecycle stages only via `LifecycleManager.transition()`, which verifies completion evidence on disk before updating `project.yaml`, `project_manifest.json`, and SQLite.
6. Never mark `review -> approved` or upload a video without SHA-256-verified human approval records created through `ApprovalManager.approve_artifact()`.
7. Run `studio validate <project-id>` after modifying any project artifact.
