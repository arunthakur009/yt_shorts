"""Versioned prompt template loader for the creative pipeline."""

from __future__ import annotations

from pathlib import Path

PROMPT_TEMPLATE_VERSION = "1.0"
PROMPTS_DIR = Path(__file__).resolve().parent


def load_prompt_template(name: str) -> str:
    """Load a system prompt markdown template by pipeline step name."""
    path = PROMPTS_DIR / f"{name}.md"
    if not path.is_file():
        raise FileNotFoundError(f"Prompt template '{name}' not found at {path}.")
    return path.read_text(encoding="utf-8").strip()
