"""Export JSON Schemas for all Beyond the Unknown Studio data models."""

from __future__ import annotations

import argparse
from pathlib import Path

from studio.config import StudioPaths
from studio.schemas import export_json_schemas


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export JSON Schema definitions for Beyond the Unknown Studio."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Destination directory for *.schema.json files (default: state/schemas).",
    )
    args = parser.parse_args()
    paths = StudioPaths.resolve()
    target = args.output_dir or (paths.state_dir / "schemas")
    written = export_json_schemas(target)
    for name, path in sorted(written.items()):
        print(f"Exported {name}: {path}")


if __name__ == "__main__":
    main()
