from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVICE = ROOT / "src/ai_karen_engine/core/model_runtime/model_download_control_service.py"
REPOSITORY = ROOT / "src/ai_karen_engine/persistence/repositories/model_download_repository.py"
RECOVERY = ROOT / "src/ai_karen_engine/core/model_runtime/model_download_publication_recovery.py"
WORKER = ROOT / "src/ai_karen_engine/core/model_runtime/model_download_worker.py"
ROUTES = ROOT / "src/ai_karen_engine/api_routes/models/model_orchestrator.py"
LIFECYCLE = ROOT / "src/ai_karen_engine/server/application_runtime.py"
MIGRATION = ROOT / "supabase/migrations/20260924010000_17_model_download_job_authority.sql"
REQUESTED_STATE_MIGRATION = (
    ROOT / "supabase/migrations/20260924195000_18_model_download_requested_state_leases.sql"
)


def _read(path: Path) -> str:
    assert path.exists(), f"required authority file missing: {path.relative_to(ROOT)}"
    return path.read_text(encoding="utf-8")


def _method_body(source: str, method: str) -> str:
    marker = f"async def {method}"
    start = source.index(marker)
    next_method = source.find("\n    async def ", start + len(marker))
    return source[start:] if next_method == -1 else source[start:next_method]


def test_postgres_is_the_only_download_job_lifecycle_authority() -> None:
    service = _read(SERVICE)
    repository = _read(REPOSITORY)
    migration = _read(MIGRATION)

    assert "self._jobs" not in service
    assert "self._tasks" not in service
    assert "asyncio.create_task(self._run_download_job" not in service
    assert "model_download_jobs" in repository
    assert "model_download_runtime_settings" in repository
    assert "CREATE TABLE IF NOT EXISTS public.model_download_jobs" in migration
    assert "CREATE TABLE IF NOT EXISTS public.model_download_runtime_settings" in migration
    assert "model_download_control.json" in service
    assert "model_download_policy.json" in service
    assert '"jobs":' not in service, "service must never rewrite JSON-backed job truth"


def test_model_download_migration_owns_updated_at_trigger_helper() -> None:
    migration = _read(MIGRATION)
    function = migration.index("CREATE OR REPLACE FUNCTION public.set_model_download_updated_at()")
    settings_trigger = migration.index("CREATE TRIGGER trg_model_download_runtime_settings_updated_at")
    jobs_trigger = migration.index("CREATE TRIGGER trg_model_download_jobs_updated_at")

    assert function < settings_trigger < jobs_trigger
    assert "EXECUTE FUNCTION public.set_updated_at()" not in migration
    assert migration.count("EXECUTE FUNCTION public.set_model_download_updated_at()") == 2
    assert "REVOKE ALL ON FUNCTION public.set_model_download_updated_at() FROM PUBLIC;" in migration


def test_claim_transaction_counts_all_live_execution_leases_before_claim() -> None:
    repository = _read(REPOSITORY)
    capacity = _method_body(repository, "_global_capacity_available")
    claim = _method_body(repository, "claim_next")

    settings_select = capacity.index("SELECT max_concurrent_downloads")
    settings_table = capacity.index("model_download_runtime_settings", settings_select)
    settings_lock = capacity.index("FOR UPDATE", settings_table)
    active_count = capacity.index("SELECT count(*)", settings_lock)
    assert settings_select < settings_table < settings_lock < active_count
    assert "lease_expires_at > clock_timestamp()" in capacity[active_count:]
    assert "status IN ('running', 'promoting', 'pause_requested')" in capacity[active_count:]
    assert "lease_token IS NOT NULL" in capacity[active_count:]

    advisory = claim.index("pg_advisory_xact_lock")
    capacity_check = claim.index("_global_capacity_available(session)", advisory)
    skip_locked = claim.index("FOR UPDATE OF jobs SKIP LOCKED", capacity_check)
    assert advisory < capacity_check < skip_locked
    assert "global_concurrency" not in claim.split("async def claim_next", 1)[1].split(") ->", 1)[0]

    service_claim = _method_body(_read(SERVICE), "claim_next_job")
    assert "global_concurrency=" not in service_claim


def test_install_target_exclusivity_is_database_owned_at_create_claim_and_promotion() -> None:
    repository = _read(REPOSITORY)
    create = _method_body(repository, "create_job")
    claim = _method_body(repository, "claim_next")
    reserve = _method_body(repository, "lease_is_valid")
    publication = _method_body(repository, "publication_guard")
    complete = _method_body(repository, "complete_job")

    assert "hashtextextended(:install_path, 0)" in repository
    assert "await _lock_install_target(session, install_path)" in create
    assert "status IN (" in create
    for status in ("'queued'", "'running'", "'promoting'", "'paused'", "'pause_requested'"):
        assert status in create
    assert 'existing["_target_reused"] = True' in create

    assert "blocker.install_path = jobs.install_path" in claim
    assert "blocker.status = 'promoting'" in claim
    assert "blocker.lease_expires_at > clock_timestamp()" in claim
    assert "superseded AS" in claim
    assert "Superseded by canonical job for the same install target" in claim

    target_lock = reserve.index("await _lock_install_target(session, install_path)")
    promotion = reserve.index("SET status = 'promoting'", target_lock)
    assert target_lock < promotion
    assert "sibling.install_path = jobs.install_path" in reserve
    assert "sibling.status = 'promoting'" in reserve
    assert "Superseded before promotion by canonical install-target owner" in reserve

    assert "await _lock_install_target(session, install_path)" in publication
    assert "FOR UPDATE" in publication
    assert "status = 'promoting'" in publication
    assert "lease_token = CAST(:lease_token AS uuid)" in publication
    assert "lease_expires_at > clock_timestamp()" in publication
    assert "await publication.complete(result_payload)" in complete
    assert "Superseded by completed canonical job for the same install target" in repository


def test_requested_control_states_retain_lease_until_execution_boundary() -> None:
    repository = _read(REPOSITORY)
    cancel = _method_body(repository, "cancel_job")
    pause = _method_body(repository, "pause_job")
    resume = _method_body(repository, "resume_job")
    heartbeat = _method_body(repository, "heartbeat")
    reserve = _method_body(repository, "lease_is_valid")
    failure = _method_body(repository, "fail_or_retry")
    failure_owner = _method_body(repository, "_fail_or_retry_in_session")
    shutdown_release = _method_body(repository, "release_for_shutdown")

    assert "cancel_requested = true" in cancel
    assert "WHEN lease_token IS NOT NULL THEN status" in cancel
    assert "Cancellation requested; active staging will not be promoted" in cancel

    assert "pause_requested = true" in pause
    assert "WHEN lease_token IS NOT NULL THEN 'pause_requested'" in pause
    assert "status IN ('queued', 'running')" in pause

    assert "status = 'paused'" in resume
    assert "lease_token IS NULL" in resume
    assert "'pause_requested'" not in resume

    assert "status IN ('running', 'promoting', 'pause_requested')" in heartbeat
    assert "cancel_requested = true OR pause_requested = true" in reserve
    assert "WHEN cancel_requested THEN 'cancelled' ELSE 'paused'" in reserve
    assert "lease_token = NULL" in reserve

    assert "_fail_or_retry_in_session" in failure
    assert "WHEN cancel_requested THEN 'cancelled'" in failure_owner
    assert "WHEN pause_requested THEN 'paused'" in failure_owner
    assert "status IN ('running', 'promoting', 'pause_requested')" in failure_owner

    assert "WHEN cancel_requested THEN 'cancelled'" in shutdown_release
    assert "WHEN pause_requested THEN 'paused'" in shutdown_release
    assert "status IN ('running', 'pause_requested')" in shutdown_release


def test_requested_state_active_lease_index_matches_runtime_accounting() -> None:
    migration = _read(REQUESTED_STATE_MIGRATION)
    assert "DROP INDEX IF EXISTS public.idx_model_download_jobs_active_lease" in migration
    assert "status IN ('running', 'promoting', 'pause_requested')" in migration
    assert "lease_token IS NOT NULL" in migration


def test_lease_mutations_are_token_fenced() -> None:
    repository = _read(REPOSITORY)
    for method in (
        "heartbeat",
        "lease_is_valid",
        "publication_guard",
        "complete_job",
        "fail_or_retry",
        "release_for_shutdown",
    ):
        body = _method_body(repository, method)
        assert "lease_token" in body, f"{method} must be lease-token fenced"


def test_promotion_is_reserved_before_filesystem_mutation() -> None:
    repository = _read(REPOSITORY)
    migration = _read(MIGRATION)
    service = _read(SERVICE)

    reserve = _method_body(repository, "lease_is_valid")
    cancel = _method_body(repository, "cancel_job")
    pause = _method_body(repository, "pause_job")
    publication = _method_body(repository, "publication_guard")
    heartbeat = _method_body(repository, "heartbeat")
    shutdown_release = _method_body(repository, "release_for_shutdown")
    execute = _method_body(service, "execute_claimed_job")

    requested_finalize = reserve.index("cancel_requested = true OR pause_requested = true")
    promotion = reserve.index("SET status = 'promoting'", requested_finalize)
    assert requested_finalize < promotion
    assert "status = 'running'" in reserve[promotion:]
    assert "cancel_requested = false" in reserve[promotion:]
    assert "pause_requested = false" in reserve[promotion:]

    assert "'promoting'" in cancel
    assert "status IN ('queued', 'running')" in pause
    assert "status = 'promoting'" in publication
    assert "status IN ('running', 'promoting', 'pause_requested')" in heartbeat
    assert "status IN ('running', 'pause_requested')" in shutdown_release
    assert "'promoting'" in migration

    staging = execute.index("stage_root = self._stage_root")
    reservation = execute.index("lease_is_valid", staging)
    publication_guard = execute.index("publication_guard", reservation)
    journal = execute.index("create_journal", publication_guard)
    filesystem_promotion = execute.index("self._publication_recovery.promote", journal)
    registry = execute.index("self._orchestrator.replace_registry_entry", filesystem_promotion)
    completion = execute.index("publication.complete", registry)
    assert staging < reservation < publication_guard < journal < filesystem_promotion < registry < completion


def test_publication_transaction_holds_row_and_target_locks_until_completion() -> None:
    repository = _read(REPOSITORY)
    service = _read(SERVICE)
    publication = _method_body(repository, "publication_guard")
    complete = _method_body(repository, "complete_job")
    execute = _method_body(service, "execute_claimed_job")

    transaction = publication.index("async with async_transaction_scope() as session")
    target_lock = publication.index("await _lock_install_target(session, install_path)", transaction)
    row_lock = publication.index("FOR UPDATE", target_lock)
    wall_clock_check = publication.index("lease_expires_at > clock_timestamp()", row_lock)
    assert transaction < target_lock < row_lock < wall_clock_check
    assert "yield _ModelDownloadPublication" in publication

    guard = execute.index("publication_guard")
    filesystem_promotion = execute.index("self._publication_recovery.promote", guard)
    registry = execute.index("self._orchestrator.replace_registry_entry", filesystem_promotion)
    terminal = execute.index("publication.complete", registry)
    assert guard < filesystem_promotion < registry < terminal
    assert "await publication.complete(result_payload)" in complete


def test_registry_publication_precedes_terminal_completion() -> None:
    service = _read(SERVICE)
    execute = _method_body(service, "execute_claimed_job")
    register = execute.index("self._orchestrator.replace_registry_entry")
    complete = execute.index("publication.complete", register)
    assert register < complete
    assert "Staging registry entry missing for promoted model" in execute


def test_routes_keep_existing_contract_and_await_durable_reads() -> None:
    routes = _read(ROUTES)
    assert '@router.get("/download/jobs"' in routes
    assert '@router.get("/download/jobs/{job_id}"' in routes
    assert '@router.post("/download/jobs/{job_id}/cancel"' in routes
    assert '@router.post("/download/jobs/{job_id}/pause"' in routes
    assert '@router.post("/download/jobs/{job_id}/resume"' in routes
    assert "jobs = await _control_service().list_jobs" in routes
    assert "await _control_service().get_job(job_id)" in routes
    assert "asyncio.create_task" not in routes


def test_application_lifecycle_owns_worker_before_database_teardown() -> None:
    lifecycle = _read(LIFECYCLE)
    worker = _read(WORKER)

    assert "app.state.model_download_worker = model_download_worker" in lifecycle
    start_index = lifecycle.index("await model_download_worker.start()")
    stop_index = lifecycle.index("await model_download_worker.stop()")
    cleanup_index = lifecycle.index("await database_config.cleanup()")
    assert start_index < stop_index < cleanup_index
    assert "_executions" in worker
    assert "_jobs" not in worker
    assert "_tasks" not in worker


def test_download_executor_stages_before_final_promotion() -> None:
    service = _read(SERVICE)
    recovery = _read(RECOVERY)
    execute = _method_body(service, "execute_claimed_job")

    staging = execute.index("stage_root = self._stage_root")
    lease_check = execute.index("lease_is_valid", staging)
    publication_guard = execute.index("publication_guard", lease_check)
    journal = execute.index("create_journal", publication_guard)
    promotion = execute.index("self._publication_recovery.promote", journal)
    registry = execute.index("self._orchestrator.replace_registry_entry", promotion)
    completion = execute.index("publication.complete", registry)
    assert staging < lease_check < publication_guard < journal < promotion < registry < completion
    assert "os.replace(staged_path, final_path)" in recovery

def test_removal_and_all_job_admission_share_registry_fence() -> None:
    repository = _read(REPOSITORY)
    for method in ("create_job", "publication_guard", "removal_guard"):
        body = _method_body(repository, method)
        shared = body.index("await _lock_publication_registry(session)")
        target = body.index("await _lock_install_target(session, install_path)")
        assert shared < target
    legacy_import = _method_body(repository, "import_legacy_jobs")
    shared = legacy_import.index("await _lock_publication_registry(session)")
    import_lock = legacy_import.index("_MODEL_DOWNLOAD_IMPORT_LOCK", shared)
    insert = legacy_import.index("INSERT INTO public.model_download_jobs", import_lock)
    assert shared < import_lock < insert

def test_persistent_removal_intent_is_database_owned_and_not_exposed_as_execution():
    repository = _read(REPOSITORY)
    migration = _read(
        ROOT / "supabase/migrations/20261212010000_85_model_download_removal_intent.sql"
    )
    assert "CREATE TABLE public.model_removal_operations" in migration
    assert "ENABLE ROW LEVEL SECURITY" in migration
    assert "REVOKE ALL ON TABLE public.model_removal_operations FROM PUBLIC" in migration
    assert "CHECK (state = 'prepared')" in migration
    prepare = _method_body(repository, "prepare_removal_intent")
    assert prepare.index("await _lock_publication_registry(session)") < prepare.index(
        "await _lock_install_target(session, install_path)"
    ) < prepare.index("INSERT INTO public.model_removal_operations")
    for method in ("create_job", "publication_guard", "removal_guard", "import_legacy_jobs"):
        assert "_has_removal_intent(" in _method_body(repository, method)
    # No destructive activation or terminal transition until recovery is qualified.
    assert "prepare_removal_intent(" not in _read(SERVICE)
    assert "prepare_removal_intent(" not in _read(ROUTES)

def test_prepared_removal_replay_uses_jsonb_equality_without_writable_row_lock() -> None:
    prepare = _method_body(_read(REPOSITORY), "prepare_removal_intent")
    assert "prior_registry_entry = CAST(:receipt AS jsonb) AS receipt_matches" in prepare
    assert 'existing["receipt_matches"] is not True' in prepare
    assert "FOR UPDATE" not in prepare

def test_removal_recovery_milestones_do_not_release_or_activate_removal():
    repository = _read(REPOSITORY)
    guard = _method_body(repository, "removal_recovery_guard")
    assert guard.index("await _lock_publication_registry(session)") < guard.index(
        "await _lock_install_target(session, row"
    )
    assert "actor_id = :actor_id AND tenant_id = :tenant_id" in guard
    assert "recovery.close()" in guard
    service = _read(SERVICE)
    reconcile = _method_body(service, "_reconcile_removal_operation")
    assert reconcile.index('await recovery.advance("restore_requested")') < reconcile.index(
        "store.restore_removal_artifacts"
    )
    assert "await self._orchestrator.replace_registry_entry(model_id, prior)" in reconcile
    assert "_reconcile_removal_operation(" not in _read(ROUTES)
    migration = _read(ROOT / "supabase/migrations/20261212020000_86_model_download_removal_recovery.sql")
    assert "GRANT UPDATE (state)" in migration
    assert "Model removal identity is immutable" in migration
    assert "DELETE FROM" not in migration

def test_retained_installation_reference_shares_lifecycle_fence_without_release():
    repository = _read(REPOSITORY)
    reserve = _method_body(repository, "reserve_installation_reference")
    assert reserve.index("await _lock_publication_registry(session)") < reserve.index(
        "await _lock_install_target(session, install_path)"
    ) < reserve.index("INSERT INTO public.model_installation_references")
    assert "_has_removal_intent(" in reserve
    assert "_has_outstanding_download(" in reserve
    for method in ("create_job", "publication_guard", "removal_guard",
                   "prepare_removal_intent", "removal_recovery_guard", "import_legacy_jobs"):
        assert "_has_installation_reference(" in _method_body(repository, method)
    assert "DELETE FROM public.model_installation_references" not in repository
    assert "reserve_installation_reference(" not in _read(ROUTES)
    service = _read(SERVICE)
    binding = _method_body(service, "_reserve_native_installation_reference")
    assert "read_current_receipt=read_current_receipt" in binding
    assert "snapshot_registry_entry(model_id)" in binding
    assert "self._validated_removal_target(model_id, entry)" in binding
    assert reserve.index("await _lock_install_target(session, install_path)") < reserve.index(
        "current = await read_current_receipt()"
    ) < reserve.index("INSERT INTO public.model_installation_references")
    assert "CAST(:current AS jsonb) = CAST(:expected AS jsonb)" in reserve
    # Only the internal service binding may reserve. No loader activation.
    assert service.count("self._repository.reserve_installation_reference(") == 1
    assert "_reserve_native_installation_reference(" not in _read(ROUTES)
    assert "_reserve_native_installation_reference(" not in _read(
        ROOT / "src/ai_karen_engine/core/model_runtime/model_manager.py"
    )

def test_library_root_changes_share_lifecycle_fence_without_bounded_history_scan():
    repository = _read(REPOSITORY)
    guard = _method_body(repository, "library_configuration_guard")
    assert guard.index("await _lock_publication_registry(session)") < guard.index("SELECT NOT (")
    for relation in ("model_download_jobs", "model_removal_operations", "model_installation_references"):
        assert relation in guard
    assert "LIMIT" not in guard
    service = _method_body(_read(SERVICE), "update_models_root")
    assert "list_jobs(" not in service
    assert service.index("self._repository.library_configuration_guard()") < service.index("update_config(")
    assert service.index("update_config(") < service.index("self.models_root = target")
    create = _method_body(repository, "create_job")
    assert create.index("await _lock_install_target(session, install_path)") < create.index("validate_target()")
