# Development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
PUPPETEER_SKIP_DOWNLOAD=1 npm install --prefix src/studio/rendering/node

pytest
ruff check src tests scripts
studio doctor
```

The full test suite renders real videos and calls Edge TTS, so it needs FFmpeg, Node.js, Chrome or Chromium, and an internet connection. YouTube and LLM tests use mocked servers and never contact the real services.

To export JSON Schemas for the core data models to `state/schemas/`:

```bash
python scripts/export_schemas.py
```

## Rules

- Keep the core usable without an LLM, coding agent, or network service.
- Define data in `studio.schemas` style: strict Pydantic models that reject unknown fields.
- Keep files and SQLite in step by going through `ProjectEngine`, `LifecycleManager`, and `ProjectRegistry`.
- Never change `creative.original_prompt` or `brief/original_prompt.txt`.
- Renders must be repeatable: no clocks, unseeded randomness, or network requests in scene templates.
- Don't put settings for one video into shared code; they belong in that project's files.
- Never commit credentials, or anything from `projects/`, `references/`, or `state/`.

[AGENTS.md](../AGENTS.md) has the detailed rules for coding agents.
