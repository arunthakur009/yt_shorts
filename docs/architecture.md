# Architecture

```text
studio (CLI)
   │
ProjectEngine ── LifecycleManager ── ProjectRegistry (SQLite)
   │
   ├── intelligence   brief, research, script, storyboard, planning, revisions
   ├── references     reference video analysis
   ├── audio          narration, captions, mixing, audio checks
   ├── rendering      code_driven and hyperframes engines
   ├── quality        video checks
   └── publishing     checksum-bound approvals
                          └── youtube   optional upload add-on
```

| Package | Responsibility |
|---|---|
| `studio.cli` | Commands and output |
| `studio.project` | Coordinates every project operation |
| `studio.lifecycle` | Status changes, evidence checks, recovery |
| `studio.registry` | SQLite index and migrations |
| `studio.schemas` | Validated data models |
| `studio.intelligence` | Creative package and dependency tracking |
| `studio.audio`, `studio.rendering`, `studio.quality` | Production |

The core has no dependency on an LLM or coding agent. Voices, LLMs, search, and rendering sit behind small interfaces and can be replaced.

## Storage

A project is a folder of readable files, and those files are the source of truth. `state/studio.db` indexes projects and their history.

```text
projects/<project-id>/
├── project.yaml              Settings
├── project_manifest.json     Status, history, and file index
├── brief/                    Original prompt (never changed) and brief
├── creative/                 Creative package and earlier versions
├── research/  script/        Readable versions of the research and script
├── storyboard/               Storyboard used for rendering
├── assets/                   Images and other media, with checksums
├── audio/                    Narration, captions, and mix
├── production/               Render plan and working files
├── renders/                  Finished videos
├── quality/                  Check results
└── approvals/  publishing/   Used by the optional upload add-on
```

## Project lifecycle

```text
draft → research → script → storyboard → assets → production
      → audio_generation → rendering → quality_check → review → approved → published
```

A project advances only when the files proving the previous step exist and are valid. Commands do this for you: `creative commit` stops at `storyboard`, and a successful final render stops at `review`.

`review` is the normal end point. `approved` and `published` are recorded only by the [YouTube upload add-on](youtube-upload.md). If you upload by hand, the project stays in `review`.

### Recovering a failed project

A failed render or check marks the project `failed` and records why; `studio status <project-id>` shows it. There is no command to resume, so use Python after fixing the cause:

```bash
python - <project-id> <<'PY'
import sys
from studio.config import StudioPaths
from studio.lifecycle import LifecycleManager
from studio.registry import ProjectRegistry

registry = ProjectRegistry(StudioPaths.resolve().db_path)
LifecycleManager(registry).resume_project(project_id=sys.argv[1])
PY
```

Then render again with a new `--output-version`.

## Approvals

Approvals are tied to SHA-256 checksums of the final video and its metadata. Changing the video, narration, music, captions, or metadata cancels them.

## Security

- API keys are read from the environment and never written to projects or logs.
- Asset paths must stay inside the project folder.
- Web results and transcripts are treated as untrusted data.
