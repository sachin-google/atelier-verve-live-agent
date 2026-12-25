#!/usr/bin/env python3
"""Export and validate canonical JSON Schemas for all Atelier Verve tools and agents.

Usage:
    uv run python scripts/export_schemas.py
    uv run python scripts/export_schemas.py --check
    uv run python scripts/export_schemas.py --output schemas.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.models.schemas import export_all_json_schemas  # noqa: E402


def validate_strict_schemas(schemas: dict[str, dict[str, Any]]) -> list[str]:
    """Returns validation errors if any root or ``$defs`` model allows extra fields."""
    errors: list[str] = []
    for name, schema in schemas.items():
        if schema.get("type") != "object":
            errors.append(f"{name}: expected root type 'object'")
        if schema.get("additionalProperties") is not False:
            errors.append(f"{name}: missing strict additionalProperties=false")
        for def_name, def_schema in (schema.get("$defs") or {}).items():
            if (
                def_schema.get("type") == "object"
                and def_schema.get("additionalProperties") is not False
            ):
                errors.append(
                    f"{name}.$defs.{def_name}: missing strict additionalProperties=false"
                )
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export and validate strict JSON Schemas for Atelier Verve."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional file path to write the JSON Schema bundle.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate strictness only without printing the full JSON payload.",
    )
    args = parser.parse_args()

    schemas = export_all_json_schemas()
    errors = validate_strict_schemas(schemas)
    if errors:
        for err in errors:
            sys.stderr.write(f"SCHEMA ERROR: {err}\n")
        return 1

    if args.check:
        sys.stdout.write(
            f"OK: validated {len(schemas)} strict JSON schemas "
            "(all root and $defs objects enforce additionalProperties=false).\n"
        )
        return 0

    payload = json.dumps(schemas, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
        sys.stdout.write(
            f"Wrote {len(schemas)} strict JSON schemas to {args.output}.\n"
        )
    else:
        sys.stdout.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
