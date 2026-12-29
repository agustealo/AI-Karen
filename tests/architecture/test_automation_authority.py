from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_automation_routes_do_not_own_process_local_registries():
    tasks = _read("src/ai_karen_engine/api_routes/automation/tasks.py")
    cron = _read("src/ai_karen_engine/api_routes/automation/cron.py")
    jobs = _read("src/ai_karen_engine/api_routes/automation/jobs.py")

    assert "_tasks_db" not in tasks
    assert "_cron_db" not in cron
    assert "automation_jobs.json" not in jobs


def test_automation_execution_never_calls_legacy_agent_task_runtime():
    cron = _read("src/ai_karen_engine/api_routes/automation/cron.py")
    job_service = _read("src/ai_karen_engine/services/job_service.py")

    forbidden = (
        "AgentTask(",
        "AgentExecutionMode.LANGGRAPH",
        "execute_task(runtime_task",
        "system-cron",
    )
    for token in forbidden:
        assert token not in cron
        assert token not in job_service


def test_automation_package_does_not_eagerly_import_cron_dependencies():
    source = _read("src/ai_karen_engine/services/automation/__init__.py")
    assert "from .definitions" not in source
    assert "from .execution" not in source


def test_supabase_does_not_advertise_noop_queue_as_production_capability():
    source = _read("src/ai_karen_engine/integrations/supabase_client.py")
    assert "NoopQueueClient" not in source
    assert '"queue": False' in source


def test_automation_migration_contains_durable_authorities_and_rls():
    sql = _read(
        "supabase/migrations/20260923010000_16_automation_scheduler_authority.sql"
    )
    for table in (
        "automation_tasks",
        "automation_jobs",
        "automation_cron_jobs",
        "automation_queue_items",
    ):
        assert f"CREATE TABLE IF NOT EXISTS public.{table}" in sql
    repository = _read("src/ai_karen_engine/persistence/repositories/automation_repository.py")
    queue = _read("src/ai_karen_engine/persistence/repositories/postgres_queue_client.py")
    assert "FOR UPDATE SKIP LOCKED" in repository
    assert "FOR UPDATE SKIP LOCKED" in queue
    assert "renew_cron_claim" in repository
    assert "renew_claim" in queue
    assert "automation_cron_tenant_scope" in sql
    assert "automation_queue_worker_scope" in sql


def test_cron_worker_claims_one_occurrence_and_heartbeats_it():
    cron = _read("src/ai_karen_engine/api_routes/automation/cron.py")
    assert "claim_due_cron_jobs(worker_id, limit=1)" in cron
    assert "run_with_cron_claim_heartbeat" in cron


def test_legacy_job_cutover_is_explicit_and_identity_bound():
    service = _read("src/ai_karen_engine/services/job_service.py")
    migration = _read(
        "src/ai_karen_engine/services/automation/legacy_job_migration.py"
    )
    repository = _read(
        "src/ai_karen_engine/persistence/repositories/automation_repository.py"
    )
    script = _read("scripts/migrate_legacy_automation_jobs.py")
    assert "assert_legacy_job_cutover_complete" in service
    assert "get_fresh_user_by_id" in migration
    assert "_legacy_task_id" in migration and "uuid.uuid5" in migration
    assert "current_digest" in migration and "source.unlink()" in migration
    assert "create_legacy_job_bundle" in repository
    assert "async_transaction_scope(tenant_id, user_id=created_by)" in repository
    assert "FOR UPDATE" in repository
    assert "--tenant-id" in script
    assert "--user-id" in script
    assert "--agent-map" in script


def test_automation_stats_route_is_registered_by_canonical_router_owner():
    source = _read("src/ai_karen_engine/server/routers.py")
    assert (
        "from ai_karen_engine.api_routes.automation.stats import "
        "router as automation_stats_router"
    ) in source
    assert (
        'RouterSpec(automation_stats_router, "/api", ("automation-stats",))'
        in source
    )


def test_cron_iana_wall_time_and_utc_claim_remain_separate():
    migration = _read(
        "supabase/migrations/20261113010000_49_automation_cron_timezone_identity.sql"
    )
    repository = _read(
        "src/ai_karen_engine/persistence/repositories/automation_repository.py"
    )
    definitions = _read(
        "src/ai_karen_engine/services/automation/definitions.py"
    )
    worker = _read("src/ai_karen_engine/api_routes/automation/cron.py")

    assert "ADD COLUMN IF NOT EXISTS timezone_id text NOT NULL DEFAULT 'UTC'" in migration
    assert "ADD COLUMN IF NOT EXISTS local_time time without time zone" in migration
    assert "next_run_at timestamptz" in _read(
        "supabase/migrations/20260923010000_16_automation_scheduler_authority.sql"
    )
    assert '"timezone_id": record.get("timezone_id") or "UTC"' in repository
    assert '"local_time": record.get("local_time")' in repository
    assert '"timestamp_utc": next_run.astimezone(timezone.utc)' in repository
    assert 'ZoneInfo(raw)' in definitions
    assert "fold=0" in definitions
    assert "candidate.astimezone(zone).replace(tzinfo=None) != wall" in definitions
    assert 'timezone_id=str(job.get("timezone_id") or "UTC")' in worker
    assert 'timezone_id: str = Field("UTC"' in worker
    # No location/geolocation pipeline may be a prerequisite for interpreting
    # a caller's explicitly chosen scheduling timezone.
    assert "resolve_location" not in definitions
    assert "geolocat" not in definitions


def test_cron_outcome_integrity_separates_timestamps_and_sanitizes_errors():
    migration = _read(
        "supabase/migrations/20261229010000_98_automation_cron_outcome_integrity.sql"
    )
    repository = _read(
        "src/ai_karen_engine/persistence/repositories/automation_repository.py"
    )
    worker = _read("src/ai_karen_engine/api_routes/automation/cron.py")

    assert "ADD COLUMN IF NOT EXISTS last_scheduled_occurrence_at timestamptz" in migration
    assert "ADD COLUMN IF NOT EXISTS last_successful_delivery_at timestamptz" in migration
    assert "ADD COLUMN IF NOT EXISTS last_execution_id uuid" in migration
    assert "ADD COLUMN IF NOT EXISTS last_outcome jsonb" in migration
    assert "last_run_at = CASE WHEN CAST(:executed AS boolean) THEN now() ELSE last_run_at END" in repository
    assert "last_execution_id = CAST(:execution_id AS uuid)" in repository
    assert "t.result_receipt->>'scheduled_cron_id' = :cron_id" in repository
    assert "preserve_reviewed_execution" in repository
    assert "record_cron_enqueue_in_transaction" in repository
    assert "AND last_outcome->>'status' IS DISTINCT FROM 'enqueued'" in repository
    assert "reconcile_queued_cron_outcome" in repository
    assert "reconcile_queued_cron_outcome" in worker
    assert "normalize_cron_outcome_for_consumer" in repository
    assert "classify_cron_dispatch_exception" in worker
    assert 'f"{type(exc).__name__}: {exc}"' not in worker
    assert 'f"blocked: awaiting review' not in worker
