#!/usr/bin/env python3
"""Migrate pre-tenant file-backed automation jobs into PostgreSQL."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ai_karen_engine.services.automation.legacy_job_migration import (
    LegacyAutomationMigrationError,
    migrate_legacy_jobs,
    recover_postgres_job_references,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Bind legacy automation jobs to an explicit durable tenant/user, "
            "preserve job IDs, verify PostgreSQL state, and remove the old JSON "
            "source after successful migration."
        )
    )
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--user-id", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--postgres-job-id", help="Recover an existing PostgreSQL inline job (dry-run by default)")
    mode.add_argument(
        "--source",
        type=Path,
        default=None,
    )
    parser.add_argument(
        "--keep-source",
        action="store_true",
        help="Keep the legacy JSON file after verified import.",
    )
    parser.add_argument(
        "--agent-map",
        type=Path,
        help=(
            "JSON object mapping each legacy/placeholder agent ID to an active "
            "registered Medusa agent ID; required when the old ID is unavailable."
        ),
    )
    parser.add_argument("--step-map", type=Path, help="Explicit zero-based saved-task mapping JSON")
    parser.add_argument("--apply-plan-revision", help="Apply only the exact inspected recovery plan")
    parser.add_argument("--confirm-quiesced-and-backed-up", action="store_true")
    return parser


def _read_agent_mapping(path: Path | None) -> dict[str, str] | None:
    if path is None:
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LegacyAutomationMigrationError(
            f"Agent mapping file is unreadable or malformed: {path}"
        ) from exc
    if not isinstance(payload, dict):
        raise LegacyAutomationMigrationError(
            "Agent mapping file must contain a JSON object"
        )
    return {str(key): str(value) for key, value in payload.items()}


async def _run(args: argparse.Namespace) -> int:
    if args.postgres_job_id is not None:
        if args.agent_map is not None or args.keep_source or args.step_map is None:
            raise LegacyAutomationMigrationError(
                "PostgreSQL recovery requires --step-map and cannot use file-import options"
            )
        def unique_object(pairs):
            obj = {}
            for key, value in pairs:
                if key in obj:
                    raise ValueError("Duplicate mapping key")
                obj[key] = value
            return obj
        try:
            mapping = json.loads(args.step_map.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise LegacyAutomationMigrationError("Step mapping is unreadable or malformed") from exc
        result = await recover_postgres_job_references(
            tenant_id=args.tenant_id, user_id=args.user_id, job_id=args.postgres_job_id,
            step_mapping=mapping, expected_revision=args.apply_plan_revision,
            confirm_quiesced_and_backed_up=args.confirm_quiesced_and_backed_up,
        )
        print(json.dumps(result, sort_keys=True))
        return 0
    if args.step_map is not None or args.apply_plan_revision is not None or args.confirm_quiesced_and_backed_up:
        raise LegacyAutomationMigrationError("Recovery options require --postgres-job-id")
    result = await migrate_legacy_jobs(
        tenant_id=args.tenant_id,
        user_id=args.user_id,
        source_path=args.source or Path("data/automation_jobs.json"),
        agent_mapping=_read_agent_mapping(args.agent_map),
        remove_source=not args.keep_source,
    )
    print(
        json.dumps(
            {
                "source": result.source,
                "source_sha256": result.source_sha256,
                "imported": result.imported,
                "already_present": result.already_present,
                "removed_source": result.removed_source,
            },
            sort_keys=True,
        )
    )
    return 0


def main() -> int:
    args = _parser().parse_args()
    try:
        return asyncio.run(_run(args))
    except LegacyAutomationMigrationError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
