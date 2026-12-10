from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "supabase" / "migrations"
EXPECTED_BASELINE = [
    "20260827005000_00_required_extensions.sql",
    "20260827010000_01_core_persona_runtime.sql",
    "20260827020000_02_auth_profile_finalization.sql",
    "20260827030000_03_memory.sql",
    "20260827040000_04_tenant_security.sql",
    "20260827050000_05_schema_security_finalization.sql",
    "20260827060000_06_auth_refresh_history.sql",
    "20260827070000_07_identity_vault.sql",
]
MIGRATION_NAME = re.compile(r"^(?P<timestamp>\d{14})_(?P<domain>[a-z0-9_]+)\.sql$")


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_canonical_baseline_is_immutable_prefix_with_ordered_forward_migrations() -> None:
    names = [path.name for path in sorted(MIGRATIONS.glob("*.sql"))]

    assert names[: len(EXPECTED_BASELINE)] == EXPECTED_BASELINE
    assert len(names) == len(set(names))

    timestamps: list[str] = []
    for name in names:
        match = MIGRATION_NAME.fullmatch(name)
        assert match is not None, f"Invalid canonical migration name: {name}"
        timestamps.append(match.group("timestamp"))

    assert timestamps == sorted(timestamps)
    assert len(timestamps) == len(set(timestamps))

    baseline_cutover = MIGRATION_NAME.fullmatch(EXPECTED_BASELINE[-1])
    assert baseline_cutover is not None
    for name in names[len(EXPECTED_BASELINE) :]:
        forward = MIGRATION_NAME.fullmatch(name)
        assert forward is not None
        assert forward.group("timestamp") > baseline_cutover.group("timestamp")


def test_fresh_install_declares_pgvector_before_vector_columns() -> None:
    extensions = _read("supabase/migrations/20260827005000_00_required_extensions.sql")
    core = _read("supabase/migrations/20260827010000_01_core_persona_runtime.sql")

    assert "CREATE EXTENSION IF NOT EXISTS vector;" in extensions
    assert "VECTOR(" in core
    assert EXPECTED_BASELINE.index(
        "20260827005000_00_required_extensions.sql"
    ) < EXPECTED_BASELINE.index("20260827010000_01_core_persona_runtime.sql")


def test_competing_primary_postgres_migration_authorities_are_absent() -> None:
    forbidden = [
        "src/ai_karen_engine/database/migration_manager.py",
        "src/ai_karen_engine/database/migrations",
        "src/ai_karen_engine/database/migration",
        "docker/database/migrations/postgres",
        "docker/database/scripts/migration-manager.py",
        "server/chat/migrations",
        "server/migrations",
    ]
    for relative in forbidden:
        assert not (ROOT / relative).exists(), relative


def test_runtime_database_code_cannot_create_or_drop_primary_schema() -> None:
    roots = [
        ROOT / "src/ai_karen_engine/database",
        ROOT / "src/ai_karen_engine/services/auth",
        ROOT / "src/ai_karen_engine/services/identity_vault",
        ROOT / "src/ai_karen_engine/extensions/platform/core/integration",
    ]
    for source_root in roots:
        for path in source_root.rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            assert "metadata.create_all" not in text, path
            assert "metadata.drop_all" not in text, path


def test_extension_models_do_not_export_schema_mutation_helpers() -> None:
    models = _read("src/ai_karen_engine/extensions/platform/core/integration/models.py")
    assert "def create_extension_tables" not in models
    assert "def drop_extension_tables" not in models
    assert '"create_extension_tables"' not in models
    assert '"drop_extension_tables"' not in models


def test_auth_and_identity_vault_preflight_are_read_only() -> None:
    auth = _read("src/ai_karen_engine/services/auth/auth_service.py")
    vault = _read(
        "src/ai_karen_engine/services/identity_vault/credential_vault_service.py"
    )
    for text in (auth, vault):
        assert "information_schema.tables" in text
        assert "create_tables_async()" not in text


def test_application_factory_does_not_run_migrations() -> None:
    factory = _read("src/ai_karen_engine/database/factory.py")
    assert "MigrationManager" not in factory
    assert "create_migration_manager" not in factory
    assert "run_migrations" not in factory


def test_migration_status_is_read_only_supabase_history() -> None:
    validator = _read("src/ai_karen_engine/services/database/migration_validator.py")
    assert "supabase_migrations.schema_migrations" in validator
    assert "Path.cwd()" not in validator
    assert "CREATE TABLE" not in validator.upper()
    assert "ALTER TABLE" not in validator.upper()
    assert "DROP TABLE" not in validator.upper()
    assert "run_migrations" not in validator


def test_deployment_uses_guarded_canonical_migration_command() -> None:
    deploy = _read("server/deployment/deploy_auth_system.py")
    operator = _read("scripts/deploy/migrate-production-database.sh")
    assert "migrate-production-database.sh" in deploy
    assert "get_migration_validator" in deploy
    assert "validation_status" in deploy
    assert "pending_count" in deploy
    assert "'migrations': await self._get_migration_status()" in deploy
    assert "database-backup.sh" in operator
    assert "supabase db push" in operator


def test_identity_vault_schema_is_migration_owned() -> None:
    migration = _read("supabase/migrations/20260827070000_07_identity_vault.sql")
    schema = _read("src/ai_karen_engine/database/identity_vault_schema.py")
    for table in (
        "identity_providers",
        "credentials",
        "credential_secrets",
        "external_accounts",
        "credential_bindings",
        "account_sessions",
        "auth_grants",
        "token_leases",
        "login_attempts",
        "credential_audit_events",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in migration
    assert "def create_schema" not in schema
    assert "def validate_schema" in schema


def test_baseline_cutover_is_documented() -> None:
    baseline = _read("docs/database/BASELINE_2026_08.md")
    supabase_readme = _read("supabase/README.md")
    assert "only primary PostgreSQL schema-evolution authority" in baseline
    assert (
        "Every subsequent schema change is a new forward-only Supabase migration"
        in baseline
    )
    assert "Production Baseline 2026-08" in supabase_readme


# Historical, non-executable-by-migration-glob snapshots. They are not schema inputs.
ROOT_SQL_ARCHIVE = "docs/archive/migrations/"
ROOT_SQL_NAMES = (
    "create_chat_runtime.sql", "create_core_tables.sql", "create_memory_items.sql",
    "create_memory_tables.sql", "create_privacy.sql", "create_rls_policies.sql",
)
TABLE_DECLARATION = re.compile(
    r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:public\.)?(\w+)\s*\(", re.I,
)
POLICY_DECLARATION = re.compile(
    r"\bCREATE\s+POLICY\s+(\w+)\s+ON\s+(?:public\.)?(\w+)", re.I,
)


def _historical_objects() -> tuple[set[str], set[tuple[str, str]]]:
    sources = [_read(ROOT_SQL_ARCHIVE + name + ".txt") for name in ROOT_SQL_NAMES]
    return (
        {table.lower() for source in sources for table in TABLE_DECLARATION.findall(source)},
        {(policy.lower(), table.lower()) for source in sources
         for policy, table in POLICY_DECLARATION.findall(source)},
    )


def test_standalone_root_sql_is_archived_not_a_migration_authority() -> None:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "-z"], cwd=ROOT, check=True, capture_output=True,
    )
    tracked = {os.fsdecode(path) for path in result.stdout.split(b"\x00") if path}
    assert tracked, "Expected a populated repository checkout"
    assert not {path for path in tracked if "/" not in path and path.lower().endswith(".sql")}
    for name in ROOT_SQL_NAMES:
        assert not (ROOT / name).exists()
        assert ROOT_SQL_ARCHIVE + name + ".txt" in tracked


def test_archived_root_sql_objects_have_canonical_declarations() -> None:
    tables, policies = _historical_objects()
    assert len(tables) == 38
    assert len(policies) == 10
    sources = [path.read_text(encoding="utf-8") for path in MIGRATIONS.glob("*.sql")]
    canonical_tables = {
        table.lower() for source in sources for table in TABLE_DECLARATION.findall(source)
    }
    canonical_policies = {
        (policy.lower(), table.lower()) for source in sources
        for policy, table in POLICY_DECLARATION.findall(source)
    }
    assert tables <= canonical_tables, sorted(tables - canonical_tables)
    assert policies <= canonical_policies, sorted(policies - canonical_policies)


def _unresolved_root_sql_lines(source: str, name: str) -> list[int]:
    destination = ROOT_SQL_ARCHIVE + name + ".txt"
    return [
        number for number, line in enumerate(source.splitlines(), start=1)
        if name in line.replace(destination, "")
    ]


def test_root_sql_reference_guard_rejects_mixed_current_and_legacy_references() -> None:
    name = ROOT_SQL_NAMES[0]
    destination = ROOT_SQL_ARCHIVE + name + ".txt"
    assert _unresolved_root_sql_lines(destination, name) == []
    assert _unresolved_root_sql_lines(f"{destination} and {name}", name) == [1]


def test_no_unresolved_standalone_root_sql_references() -> None:
    violations = []
    for name in ROOT_SQL_NAMES:
        result = subprocess.run(
            ["git", "grep", "-I", "-l", "-z", "-F", "-e", name, "--", ".",
             ":(exclude)tests/architecture/test_production_database_baseline_contract.py"],
            cwd=ROOT, capture_output=True,
        )
        assert result.returncode in (0, 1), result.stderr.decode(errors="replace")
        for raw in result.stdout.split(b"\x00"):
            if not raw:
                continue
            path = os.fsdecode(raw)
            source = (ROOT / path).read_text(encoding="utf-8", errors="replace")
            violations.extend(
                f"{path}:{number}" for number in _unresolved_root_sql_lines(source, name)
            )
    assert not violations, "Unresolved legacy SQL references:\n" + "\n".join(violations)


def test_live_catalog_preserves_archived_root_sql_objects() -> None:
    """Opt-in disposable PostgreSQL qualification, never a production DB connection."""
    import pytest

    container = os.getenv("KROOT_SCHEMA_CATALOG_CONTAINER")
    if container is None:
        pytest.skip("Requires isolated PostgreSQL baseline workflow")
    expected = (
        f"ai-karen-postgres-{os.environ['GITHUB_RUN_ID']}-"
        f"{os.environ['GITHUB_RUN_ATTEMPT']}"
    )
    assert container == expected, "Refuse non-workflow database container"

    def query(sql: str) -> list[str]:
        result = subprocess.run(
            ["docker", "exec", container, "psql", "-X", "-At", "-F", "|",
             "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "ai_karen", "-c", sql],
            check=True, capture_output=True, text=True, timeout=30,
        )
        return result.stdout.splitlines()

    tables, policies = _historical_objects()
    actual_tables = set(query(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
    ))
    assert tables <= actual_tables, sorted(tables - actual_tables)
    actual_policies = {
        tuple(row.split("|")) for row in query(
            "SELECT p.policyname, p.tablename FROM pg_policies p "
            "JOIN pg_class c ON c.relname = p.tablename "
            "JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = p.schemaname "
            "WHERE p.schemaname = 'public' AND c.relrowsecurity "
            "AND p.qual IS NOT NULL AND p.with_check IS NOT NULL"
        )
    }
    assert policies <= actual_policies, sorted(policies - actual_policies)
