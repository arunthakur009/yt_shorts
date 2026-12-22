"""End-to-end CLI tests via Typer CliRunner against isolated workspaces."""

from __future__ import annotations

import re
from pathlib import Path

from typer.testing import CliRunner

from studio.cli import app
from studio.config import ORIGINAL_PROMPT_FILENAME, StudioPaths

runner = CliRunner()


def _extract_project_id(output: str) -> str:
    match = re.search(r"Created project\s+([a-z0-9-]+)", output)
    assert match, f"Could not find project ID in output:\n{output}"
    return match.group(1)


def test_cli_help_and_doctor(isolated_paths: StudioPaths) -> None:
    help_res = runner.invoke(app, ["--help"])
    assert help_res.exit_code == 0
    assert "Beyond the Unknown Studio" in help_res.stdout
    for cmd in ("create", "list", "show", "validate", "status", "doctor"):
        assert cmd in help_res.stdout

    doc_res = runner.invoke(app, ["doctor", "--base-dir", str(isolated_paths.base_dir)])
    assert doc_res.exit_code == 0
    assert "SQLite Registry" in doc_res.stdout
    assert "OK" in doc_res.stdout


def test_cli_create_from_prompt_and_prompt_file_and_inspect(
    isolated_paths: StudioPaths,
    tmp_path: Path,
) -> None:
    base_arg = str(isolated_paths.base_dir)

    # 1. Create via direct prompt
    res1 = runner.invoke(
        app,
        [
            "create",
            "Create a cinematic Short about the Mary Celeste mystery",
            "--base-dir",
            base_arg,
        ],
    )
    assert res1.exit_code == 0, res1.output
    pid1 = _extract_project_id(res1.stdout)
    assert "youtube_short" in res1.stdout

    # 2. Create via --prompt-file
    idea_file = tmp_path / "idea.md"
    file_prompt = "# Point Nemo\nExplain the most remote spot on Earth in 45 seconds.\n"
    idea_file.write_text(file_prompt, encoding="utf-8")

    res2 = runner.invoke(
        app,
        [
            "create",
            "--prompt-file",
            str(idea_file),
            "--template",
            "documentary",
            "--base-dir",
            base_arg,
        ],
    )
    assert res2.exit_code == 0, res2.output
    pid2 = _extract_project_id(res2.stdout)
    assert pid1 != pid2
    assert (
        isolated_paths.projects_dir / pid2 / ORIGINAL_PROMPT_FILENAME
    ).read_text(encoding="utf-8") == file_prompt

    # 3. List both projects
    list_res = runner.invoke(app, ["list", "--base-dir", base_arg])
    assert list_res.exit_code == 0
    assert pid1 in list_res.stdout
    assert pid2 in list_res.stdout

    # 4. Show & Status
    show_res = runner.invoke(app, ["show", pid1, "--base-dir", base_arg])
    assert show_res.exit_code == 0
    assert "Mary Celeste mystery" in show_res.stdout
    assert "project.yaml" in show_res.stdout

    status_res = runner.invoke(app, ["status", pid1, "--base-dir", base_arg])
    assert status_res.exit_code == 0
    assert "draft" in status_res.stdout

    # 5. Validate passes, then fails with non-zero exit code when file deleted
    val_ok = runner.invoke(app, ["validate", pid1, "--base-dir", base_arg])
    assert val_ok.exit_code == 0

    (isolated_paths.projects_dir / pid1 / "project.yaml").unlink()
    val_fail = runner.invoke(app, ["validate", pid1, "--base-dir", base_arg])
    assert val_fail.exit_code != 0
