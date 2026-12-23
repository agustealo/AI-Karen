"""Static guard: the calendar migration preserves the canonical schema authority.

Not a substitute for applying the migration on a disposable PostgreSQL; the
live suite covers that when a database is available.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS = ROOT / "supabase" / "migrations"
VERSION = "20261223010000"
NAME = "20261223010000_92_personal_calendar_events.sql"
RECURRENCE_VERSION = "20261224010000"
RECURRENCE_NAME = "20261224010000_93_calendar_recurrence.sql"


def _sql() -> str:
    return (MIGRATIONS / NAME).read_text()


def _recurrence_sql() -> str:
    return (MIGRATIONS / RECURRENCE_NAME).read_text()


def test_calendar_migration_is_forward_only_and_uniquely_versioned():
    paths = sorted(MIGRATIONS.glob("*.sql"))
    versions = [path.name.split("_", 1)[0] for path in paths]
    assert versions.count(VERSION) == 1
    assert versions.count(RECURRENCE_VERSION) == 1
    assert versions.index(VERSION) < versions.index(RECURRENCE_VERSION)
    sql = _sql()
    assert sql.count("BEGIN;") == 1
    assert sql.count("COMMIT;") == 1
    assert "DROP TABLE" not in sql
    assert "ALTER TABLE public.automation_tasks" not in sql


def test_recurrence_migration_is_additive_and_tenant_scoped():
    sql = _recurrence_sql()
    assert sql.count("BEGIN;") == 1
    assert sql.count("COMMIT;") == 1
    assert "DROP TABLE" not in sql
    assert "ADD COLUMN recurrence_rule text" in sql
    assert "CREATE TABLE public.personal_calendar_event_exceptions (" in sql
    assert "CREATE TABLE public.personal_calendar_exception_receipts (" in sql
    assert "UNIQUE (series_id, occurrence_key)" in sql
    assert "REFERENCES public.personal_calendar_events (id, tenant_id, owner_id)" in sql
    for table in (
        "personal_calendar_event_exceptions",
        "personal_calendar_exception_receipts",
    ):
        assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY;" in sql
        assert f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY;" in sql
    assert "action IN ('cancelled', 'overridden')" in sql
    assert "operation IN ('cancel', 'override', 'split')" in sql


def test_calendar_tables_anchor_scope_and_receipts():
    sql = _sql()
    assert "CREATE TABLE public.personal_calendar_events (" in sql
    assert "REFERENCES public.tenants(id) ON DELETE CASCADE" in sql
    assert "REFERENCES public.auth_users(user_id) ON DELETE RESTRICT" in sql
    assert "CONSTRAINT uq_calendar_event_scope UNIQUE (id, tenant_id, owner_id)" in sql
    assert "CREATE TABLE public.personal_calendar_mutation_receipts (" in sql
    assert "PRIMARY KEY (tenant_id, owner_id, idempotency_key)" in sql
    assert "REFERENCES public.personal_calendar_events (id, tenant_id, owner_id)" in sql
    assert "CHECK (operation IN ('create', 'update', 'cancel'))" in sql


def test_calendar_temporal_representation_is_mutually_exclusive():
    sql = _sql()
    assert "CONSTRAINT ck_calendar_event_temporal CHECK (" in sql
    assert "starts_at IS NOT NULL AND ends_at IS NOT NULL" in sql
    assert "start_date IS NULL AND end_date IS NULL" in sql
    assert "end_date > start_date" in sql
    assert "starts_at timestamptz," in sql
    assert "start_date date," in sql


def test_calendar_rls_is_enabled_and_forced():
    sql = _sql()
    for table in ("personal_calendar_events", "personal_calendar_mutation_receipts"):
        assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY;" in sql
        assert f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY;" in sql
    assert sql.count("app.current_tenant_id") == 4
