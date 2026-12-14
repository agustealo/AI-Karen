"""Architecture guards for KAREN's production first-run path.

These tests intentionally inspect source contracts instead of booting infrastructure.
The container-level proof remains scripts/ci/production-first-boot-smoke.sh.
"""

from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
AUTH_ROUTE = ROOT / "src/ai_karen_engine/api_routes/auth/auth.py"
AUTH_SERVICE = ROOT / "src/ai_karen_engine/services/auth/auth_service.py"
SMOKE = ROOT / "scripts/ci/production-first-boot-smoke.sh"
WORKFLOW = ROOT / ".github/workflows/production-first-boot-smoke.yml"
AUTH_MIDDLEWARE = ROOT / "src" / "ai_karen_engine" / "auth" / "auth_middleware.py"
DATABASE_STARTUP = ROOT / "src" / "ai_karen_engine" / "services" / "database" / "database_config.py"
DATABASE_FACTORY = ROOT / "src" / "ai_karen_engine" / "database" / "factory.py"
TENANT_MIGRATION = ROOT / "supabase" / "migrations" / "20260916010000_14_auth_tenant_authority.sql"
EXTENSION_VALIDATOR = ROOT / "src" / "ai_karen_engine" / "extensions" / "platform" / "core" / "registry" / "validator.py"
CRAWL4AI_INTEGRATION = ROOT / "src" / "ai_karen_engine" / "integrations" / "web" / "crawl4ai_integration.py"
LEGACY_AUTH_SEED = ROOT / "src" / "ai_karen_engine" / "database" / "seed" / "auth_seed.py"
DATABASE_SEED_INIT = ROOT / "src" / "ai_karen_engine" / "database" / "seed" / "__init__.py"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _function_source(source: str, *names: str) -> str:
    """Return only the named function bodies so unrelated routes cannot trip guards."""
    tree = ast.parse(source)
    segments: list[str] = []
    wanted = set(names)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted:
            segment = ast.get_source_segment(source, node)
            if segment:
                segments.append(segment)

    found_names = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted
    }
    missing = wanted - found_names
    assert not missing, f"missing first-run handlers: {sorted(missing)}"
    return "\n\n".join(segments)


def test_first_run_route_stays_thin_and_delegates_to_auth_authority() -> None:
    source = _read(AUTH_ROUTE)
    handlers = _function_source(source, "check_first_run", "first_run_setup")

    assert '@router.get("/first-run")' in source
    assert '@router.post("/first-run/setup")' in source
    assert "auth_service_instance.is_first_run()" in handlers
    assert "auth_svc.create_first_admin(" in handlers
    assert "auth_svc.authenticate_user(" in handlers
    assert "Depends(get_auth_service)" in handlers
    assert "_serialize_permissions(user_data)" in handlers
    assert 'key="kari_session"' in handlers
    assert "httponly=True" in handlers

    forbidden_bootstrap_authority = (
        "session.add(Tenant(",
        "session.add(AuthUser(",
        "pg_advisory_xact_lock",
        "select_provider(",
        "execute_plugin(",
        "execute_tool(",
        "subprocess.",
        "CREATE TABLE",
    )
    leaked = [marker for marker in forbidden_bootstrap_authority if marker in handlers]
    assert not leaked, f"first-run ingress gained forbidden authority: {leaked}"


def test_auth_routes_do_not_call_fastapi_dependency_provider_directly() -> None:
    source = _read(AUTH_ROUTE)

    assert "await get_auth_service()" not in source
    assert "db_session: AsyncSession = Depends(get_async_db_session_dependency)" in source


def test_auth_service_owns_durable_one_time_bootstrap() -> None:
    source = _read(AUTH_SERVICE)

    assert "async def create_first_admin(" in source
    assert "pg_advisory_xact_lock" in source
    assert "select(func.count()).select_from(AuthUser)" in source
    assert "First-run setup has already been completed" in source
    assert "Tenant(" in source
    assert "roles=[UserRole.ADMIN, UserRole.USER]" in source
    assert 'action="auth.first_admin.created"' in source


def test_auth_initialization_requires_migration_owned_schema() -> None:
    source = _read(AUTH_SERVICE)

    assert "Verify migration-owned auth tables exist; never create schema at runtime." in source
    for table in (
        '"tenants"',
        '"auth_users"',
        '"auth_sessions"',
        '"auth_refresh_token_history"',
    ):
        assert table in source
    assert "Missing migration-owned auth tables" in source


def test_auth_readiness_is_public_during_first_run() -> None:
    source = _read(AUTH_MIDDLEWARE)

    assert '"/api/auth/health"' in source


def test_runtime_startup_cannot_seed_default_identities() -> None:
    for path in (DATABASE_STARTUP, DATABASE_FACTORY):
        source = _read(path)
        assert "seed_default_auth" not in source
        assert "DEFAULT_ADMINS" not in source


def test_legacy_default_auth_seed_is_retired() -> None:
    assert not LEGACY_AUTH_SEED.exists()

    source = _read(DATABASE_SEED_INIT)
    for token in (
        "seed_default_auth",
        "seed_auth_data",
        "DEFAULT_ADMINS",
        "DEFAULT_ADMIN_PASSWORD_HASH",
    ):
        assert token not in source


def test_tenant_schema_is_owned_by_forward_migration() -> None:
    source = _read(TENANT_MIGRATION)

    assert "CREATE TABLE IF NOT EXISTS public.tenants" in source
    assert "FOREIGN KEY (tenant_id)" in source
    assert "REFERENCES public.tenants (id)" in source
    assert "NOT VALID" in source


def test_first_boot_extension_prompt_validation_uses_canonical_registry_api() -> None:
    source = _read(EXTENSION_VALIDATOR)

    assert "registry.get(" not in source
    assert "registry.get_prompt(" in source
    assert 'mode_value in {"none", "default"}' in source
    assert "PromptNotFoundError" in source


def test_first_boot_crawl4ai_imports_robots_policy() -> None:
    source = _read(CRAWL4AI_INTEGRATION)

    assert (
        "from ai_karen_engine.integrations.web.robots_policy import RobotsPolicy"
        in source
    )
    assert "self.robots_policy = RobotsPolicy(" in source


def test_production_first_run_smoke_proves_durability_and_reentry_denial() -> None:
    source = _read(SMOKE)

    required_fragments = (
        "applying canonical migrations to an empty database",
        "/api/auth/first-run",
        "/api/auth/first-run/setup",
        "expected duplicate first-run setup to return HTTP 400",
        "SELECT COUNT(*) FROM auth_users",
        "expected exactly one durable bootstrap user",
        "SELECT COUNT(*) FROM tenants WHERE is_active = TRUE",
        "restarting exact production image",
        "completed first-run state survive restart",
        "/api/auth/login",
        "/api/auth/me",
        "PRODUCTION FIRST-RUN SMOKE PASSED",
    )
    for fragment in required_fragments:
        assert fragment in source


def test_first_run_smoke_is_a_dedicated_ci_gate() -> None:
    source = _read(WORKFLOW)

    assert "name: Production First-Boot Smoke" in source
    assert "Run first-run architecture contract" in source
    assert "pytest tests/architecture/test_first_run_system_contract.py -q" in source
    assert "docker build --target app" in source
    assert "bash scripts/ci/production-first-boot-smoke.sh" in source



def test_first_boot_builds_stamped_api_and_web_images() -> None:
    """A synthetic PR merge has its own source SHA; CI must stamp that exact tree."""
    source = _read(WORKFLOW)
    api = source.split("      - name: Build production API image", 1)[1].split(
        "\n      - name:", 1
    )[0]
    web = source.split("      - name: Build production web image", 1)[1].split(
        "\n      - name:", 1
    )[0]
    for build in (api, web):
        assert '[[ "$GITHUB_SHA" =~ ^[a-f0-9]{40}$ ]]' in build
        assert '--build-arg KAREN_DEPLOYED_COMMIT_SHA="$GITHUB_SHA"' in build
    assert "test \"$(git rev-parse HEAD)\" = \"$GITHUB_SHA\"" in source
    proof = source.split(
        "      - name: Prove both built images carry the checked-out CI source identity",
        1,
    )[1].split("\n      - name:", 1)[0]
    assert 'for service in api web; do' in proof
    assert 'docker image inspect --format' in proof
    assert 'test "$revision" = "$GITHUB_SHA"' in proof
    assert '[[ "$image_id" =~ ^sha256:[a-f0-9]{64}$ ]]' in proof
    assert "GITHUB_STEP_SUMMARY" in proof


def test_production_boot_requires_canonical_composer_draft_schema() -> None:
    source = _read(SMOKE)
    assert 'proving composer-draft schema, ownership constraints and forced RLS' in source
    assert "to_regclass('public.conversation_composer_drafts')" in source
    assert "relrowsecurity AND relforcerowsecurity" in source
    assert "conversation_composer_draft_owner" in source
    assert "column_name = 'revision'" in source
    assert "missing or its ownership safeguards are incomplete" in source
    assert source.index("proving composer-draft schema") < source.index(
        "booting production API image"
    )


def test_base_image_package_retry_preserves_integrity_checks() -> None:
    """A transient Debian mirror mismatch is retried, never worked around unsafely."""
    dockerfile = _read(ROOT / "Dockerfile")
    base = dockerfile.split("FROM ${KAREN_PYTHON_BASE_IMAGE} AS base", 1)[1].split(
        "FROM base AS runtime", 1
    )[0]
    assert "for attempt in 1 2 3; do" in base
    assert "rm -rf /var/lib/apt/lists/*" in base
    assert "apt-get update -o Acquire::Retries=3" in base
    assert "apt-get -o Acquire::Retries=3 install -y" in base
    assert 'if [ "$attempt" -eq 3 ]; then' in base
    assert "exit 1" in base
    assert "apt-get clean" in base
    assert "sleep \"$((attempt * 5))\"" in base
    assert "--allow-unauthenticated" not in base
    assert "--allow-insecure-repositories" not in base
    assert "--fix-missing" not in base


def test_disposable_communications_browser_is_opt_in_and_isolated() -> None:
    workflow = _read(WORKFLOW)
    smoke = _read(SMOKE)
    fixture = _read(ROOT / "scripts/ci/communications_browser_fixture.py")
    runner = _read(ROOT / "scripts/ci/communications_browser_smoke.py")
    assert "communications_browser:" in workflow
    assert "default: false" in workflow.split("communications_browser:", 1)[1].split("  push:", 1)[0]
    assert "kcomm-02e-disposable-browser-proof-" not in workflow
    assert workflow.count("github.event_name == 'workflow_dispatch' && inputs.communications_browser == true") == 3
    # Three Communications opt-ins plus the separate first-run browser admission.
    assert workflow.count("github.event.pull_request.head.repo.full_name == github.repository") == 4
    assert workflow.count("contains(github.event.pull_request.labels.*.name, 'ci:communications-browser')") == 3
    assert "pull_request_target:" not in workflow
    assert "contents: read" in workflow
    assert "kcomm-03g-signed-invalidation-proof-" not in workflow
    assert 'COMMS_BROWSER_PROOF="${KAREN_SMOKE_COMMS_BROWSER_PROOF:-false}"' in smoke
    assert "Communications fixture proof must not contact a live model" in smoke
    assert "Refusing non-disposable database target" in fixture
    assert "Only explicitly isolated loopback origin allowed" in runner
    assert "API host binding is not the isolated smoke container" in runner
    assert "Exactly two passing browser scenarios without skips or retries required" in runner
    assert "DISPOSABLE COMMUNICATIONS SIGNED-SESSION LIFECYCLE PROOF PASSED" in runner


def test_canonical_factory_installs_request_target_privacy_before_ingress():
    source = _read(ROOT / "src/ai_karen_engine/app.py")
    tree = ast.parse(source)
    factory = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "create_app")
    calls = [
        node.value.func.id
        for node in factory.body
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
    ]
    assert calls.count("install_request_target_privacy_filter") == 1
    assert calls.index("install_request_target_privacy_filter") < calls.index("_validate_environment")
    smoke = _read(SMOKE)
    assert "/health/live?search=" in smoke
    assert 'grep -Fq "$privacy_marker"' in smoke
    assert "privacy_after <= privacy_before" in smoke
    assert "PRODUCTION REQUEST TARGET PRIVACY PROOF PASSED" in smoke


def test_disposable_communications_invalidation_requires_real_broker_and_browser_receipts() -> None:
    smoke = _read(SMOKE)
    fixture = _read(ROOT / "scripts/ci/communications_browser_fixture.py")
    runner = _read(ROOT / "scripts/ci/communications_browser_smoke.py")
    spec = _read(ROOT / "src/ui_launchers/Karen-AI-Theme/e2e/comms-visual-acceptance.spec.ts")
    block = smoke.split('if [[ "${COMMS_BROWSER_PROOF}" == "true" ]]; then', 1)[1].split("\nfi", 1)[0]
    assert "-e KARI_ENABLE_COMMUNICATIONS_INVALIDATION=true" in block
    assert "-e KARI_ENABLE_COMMUNICATIONS_INVALIDATION_WAIT=true" in block
    assert "Refusing non-disposable Redis target" in fixture
    assert "pubsub_numsub(*channels)" in fixture
    assert "DISPOSABLE COMMUNICATIONS BROKER WITNESS PASSED" in runner
    assert 'stats.get("expected") != 2' in runner
    assert "DISPOSABLE COMMUNICATIONS SIGNED-SESSION INVALIDATION PROOF PASSED" in runner
    assert 'await witness([ownerA, ownerB], 1)' in spec
    assert 'expect(sequence[0]).toBe("hint")' in spec
    assert 'expect(sequence[1]).toBe("read")' in spec
    assert 'expect(await foreign.json()).toEqual({ changed: false })' in spec
    assert 'page.waitForEvent("requestfailed"' in spec
    assert 'await witness([ownerB], 0)' in spec
    assert 'expect([401, 403]).toContain(rejection.status())' in spec
    assert 'expect(rejectionBody).not.toHaveProperty("changed")' in spec


def test_communications_failure_diagnostics_do_not_disclose_private_report(capsys) -> None:
    import importlib.util

    path = ROOT / "scripts/ci/communications_browser_smoke.py"
    spec = importlib.util.spec_from_file_location("communications_browser_smoke", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.report_failure_summary({"suites": [{"specs": [{
        "title": "KCOMM-03G: committed change delivery, cancellation and live session revocation",
        "tests": [{
            "status": "unexpected",
            "annotations": [{"type": "kcomm-stage", "description": "private-secret"},
                            {"type": "kcomm-stage", "description": "revoke"},
                            {"type": "kcomm-hint-http", "description": "503"},
                            {"type": "kcomm-hint-http", "description": "private-secret"},
                            {"type": "kcomm-hint-failure", "description": "invalidation_unavailable"},
                            {"type": "kcomm-hint-failure", "description": "private-secret"},
                            {"type": "kcomm-revoked-http", "description": "401"},
                            {"type": "kcomm-revoked-body", "description": "json"},
                            {"type": "kcomm-revoked-body", "description": "private-secret"}],
            "results": [{"status": "failed", "errors": [{
                "message": "private-secret", "stack": "private-secret /tmp/comms-visual-acceptance.spec.ts:123:45",
                "location": {"file": "/tmp/private-secret/comms-visual-acceptance.spec.ts", "line": 124, "column": 5},
            }]}],
        }],
    }]}]})
    output = capsys.readouterr().out
    assert "scenario=KCOMM-03G status=unexpected stage=revoke" in output
    assert "KCOMM_BROWSER_RESULT status=failed" in output
    assert "KCOMM_BROWSER_HINT_HTTP status=503" in output
    assert "KCOMM_BROWSER_REVOKED_HTTP status=401" in output
    assert "KCOMM_BROWSER_REVOKED_BODY state=json" in output
    assert "KCOMM_BROWSER_HINT_FAILURE kind=invalidation_unavailable" in output
    assert "line=123 column=45" in output
    assert "line=124 column=5" in output
    assert "private-secret" not in output

    # Backend logs remain private even if an unexpected exception contains
    # secrets or a user supplies text resembling a diagnostic event.
    module.report_backend_failure_summary("\n".join([
        "2026-01-01 - ai_karen_engine.core.realtime.inbox_invalidation - WARNING - communications.invalidation.wait_unavailable",
        "2026-01-01 - ai_karen_engine.middleware.rate_limit - ERROR - Rate limit enforcement unavailable: TimeoutError",
        "2026-01-01 - ai_karen_engine.middleware.rate_limit - ERROR - Rate limit enforcement unavailable: private-secret",
        '{"name":"ai_karen_engine.api_routes.content.communications","message":"communications.inbox.unavailable","error_type":"AttributeError","user_id":"private-secret"}',
        '{"name":"untrusted","message":"communications.invalidation.wait_unavailable","error_type":"private-secret"}',
        "private-secret",
    ]))
    output = capsys.readouterr().out
    assert "kind=wait_unavailable error_type=unknown count=1" in output
    assert "kind=rate_limit_unavailable error_type=TimeoutError count=1" in output
    assert "kind=rate_limit_unavailable error_type=unknown count=1" in output
    assert "kind=inbox_unavailable error_type=AttributeError count=1" in output
    assert "private-secret" not in output
    assert output.count("KCOMM_BACKEND_EVENT ") == 4

    correlation = "fe95b316-10ac-42ee-92ce-0cdbe4c5a7a6"
    foreign = "fe95b316-10ac-42ee-92ce-0cdbe4c5a7a7"
    module.report_backend_failure_summary("\n".join([
        '{"logger":"ai_karen_engine.core.realtime.inbox_invalidation","message":"communications.invalidation.wait_unavailable reason=duplicate_owner","reason":"duplicate_owner","error_type":"InboxInvalidationUnavailable","correlation_id":"' + correlation + '","private":"private-secret"}',
        '{"name":"ai_karen_engine.core.realtime.inbox_invalidation","message":"communications.invalidation.wait_admitted","correlation_id":"' + foreign + '"}',
        '{"name":"ai_karen_engine.core.realtime.inbox_invalidation","message":"communications.invalidation.wait_unavailable","reason":"private-secret","error_type":"private-secret","correlation_id":"' + correlation + '"}',
    ]), correlations={correlation})
    output = capsys.readouterr().out
    assert "kind=wait_unavailable error_type=InboxInvalidationUnavailable count=1 reason=duplicate_owner" in output
    assert "kind=wait_unavailable error_type=unknown count=1 reason=unknown" in output
    assert "wait_admitted" not in output
    assert correlation not in output and foreign not in output and "private-secret" not in output
    assert output.count("KCOMM_CORRELATED_BACKEND_EVENT ") == 2
    assert module.safe_correlation("private-secret") is None
    assert module.safe_correlation(correlation.upper()) == correlation

    import hashlib

    trace_tag = hashlib.sha256(correlation.encode("ascii")).hexdigest()
    foreign_tag = hashlib.sha256(foreign.encode("ascii")).hexdigest()
    module.report_backend_failure_summary("\n".join([
        "2026-01-01 - ai_karen_engine.core.realtime.inbox_invalidation - WARNING - communications.invalidation.wait_unavailable reason=duplicate_owner trace=" + trace_tag,
        "2026-01-01 - ai_karen_engine.core.realtime.inbox_invalidation - INFO - communications.invalidation.wait_admitted trace=" + foreign_tag,
        "2026-01-01 - untrusted - WARNING - communications.invalidation.wait_unavailable reason=duplicate_owner trace=" + trace_tag,
    ]), correlations={correlation})
    output = capsys.readouterr().out
    assert "kind=wait_unavailable error_type=unknown count=1 reason=duplicate_owner" in output
    assert output.count("KCOMM_CORRELATED_BACKEND_EVENT ") == 1
    assert trace_tag not in output and foreign_tag not in output and correlation not in output


 
def test_logging_handler_proof_runs_in_the_built_api_image():
    """Keep the pytest-only architecture stage free of application imports."""
    workflow = _read(WORKFLOW)
    proof = workflow.index("name: Verify correlated logging sinks in production API image")
    build = workflow.index("name: Build production API image")
    browser = workflow.index("name: Execute real production first boot")
    assert build < proof < browser
    block = workflow[proof:workflow.index("name: Build production web image", proof)]
    assert "docker run --rm --network none" in block
    assert "ai-karen-api:beta python -" in block
    assert "from ai_karen_engine.server.logging_setup import configure_logging" in block
    assert "PRODUCTION CORRELATED LOGGING SINK PROOF PASSED" in block


def test_retired_manual_admin_entrypoints_cannot_mutate_accounts(tmp_path) -> None:
    """The legacy paths are fail-closed during caller migration, not a second bootstrap."""
    import subprocess
    import sys

    paths = (
        "create_first_admin.py",
        "scripts/admin/create_admin.py",
        "scripts/admin/update_first_admin_user.py",
        "scripts/admin/update_admin_password.py",
    )
    for relative in paths:
        path = ROOT / relative
        # Verify inert source before running it. Never execute a resurrected SQL writer.
        tree = ast.parse(_read(path))
        assert len(tree.body) == 2, relative
        assert isinstance(tree.body[0], ast.Expr)
        assert isinstance(tree.body[0].value, ast.Constant)
        assert isinstance(tree.body[0].value.value, str)
        guard = tree.body[1]
        assert isinstance(guard, ast.If)
        assert ast.unparse(guard.test) == "__name__ == '__main__'"
        assert not guard.orelse and len(guard.body) == 1
        statement = guard.body[0]
        assert isinstance(statement, ast.Raise) and statement.cause is None
        assert isinstance(statement.exc, ast.Call)
        assert isinstance(statement.exc.func, ast.Name)
        assert statement.exc.func.id == "SystemExit"
        assert not statement.exc.keywords and len(statement.exc.args) == 1
        assert isinstance(statement.exc.args[0], ast.Constant)
        assert isinstance(statement.exc.args[0].value, str)
        result = subprocess.run(
            [sys.executable, "-I", str(path)],
            cwd=tmp_path, env={}, capture_output=True, text=True, timeout=5,
        )
        assert result.returncode == 1, relative
        assert not result.stdout, relative
        assert "No account changes were made." in result.stderr
        assert "/api/auth/first-run/setup" in result.stderr
        assert not list(tmp_path.iterdir()), relative


def test_first_run_browser_report_requires_exact_single_execution() -> None:
    """The real-browser runner must not certify empty, skipped or retried reports."""
    import copy
    import importlib.util
    import pytest

    path = ROOT / "scripts/ci/first_run_browser_smoke.py"
    spec = importlib.util.spec_from_file_location("first_run_browser_smoke", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    good = {
        "errors": [],
        "stats": {"expected": 1, "unexpected": 0, "skipped": 0, "flaky": 0},
        "suites": [{"specs": [{"title": module.TITLE, "tests": [{
            "status": "expected", "expectedStatus": "passed",
            "projectName": "chromium", "results": [{"status": "passed"}],
        }]}]}],
    }
    module.verify_report(good)
    for key, value in (("expected", 0), ("unexpected", 1), ("skipped", 1), ("flaky", 1)):
        bad = copy.deepcopy(good)
        bad["stats"][key] = value
        with pytest.raises(RuntimeError):
            module.verify_report(bad)
    for key, value in (
        ("projectName", "webkit"), ("expectedStatus", "failed"),
        ("results", [{"status": "failed"}, {"status": "passed"}]),
    ):
        bad = copy.deepcopy(good)
        bad["suites"][0]["specs"][0]["tests"][0][key] = value
        with pytest.raises(RuntimeError):
            module.verify_report(bad)
    bad = copy.deepcopy(good)
    bad["suites"] = []
    with pytest.raises(RuntimeError):
        module.verify_report(bad)


def test_first_run_browser_recovery_preserves_default_http_bootstrap() -> None:
    smoke = _read(SMOKE)
    runner = _read(ROOT / "scripts/ci/first_run_browser_smoke.py")
    config = _read(ROOT / "src/ui_launchers/Karen-AI-Theme/e2e/playwright.config.ts")
    browser = _read(ROOT / "src/ui_launchers/Karen-AI-Theme/e2e/first-run-recovery-live.spec.ts")
    assert 'FIRST_RUN_BROWSER_PROOF="${KAREN_SMOKE_FIRST_RUN_BROWSER_PROOF:-false}"' in smoke
    assert 'First-run browser recovery requires its own disposable smoke invocation' in smoke
    assert smoke.index("scripts/ci/first_run_browser_smoke.py") < smoke.index("proving bootstrap is one-time")
    assert 'expected exactly one durable bootstrap user' in smoke
    assert 'completed first-run state survive restart' in smoke
    assert 'org.opencontainers.image.revision' in runner
    assert 'TemporaryDirectory' in runner and '"--retries=0"' in runner
    assert 'firstRunBrowserAcceptance' in config
    assert 'playwright.request.newContext' in browser
    assert 'upstream.status() === 201' in browser
    assert "route.abort('failed')" in browser
    assert "context.request.get('/api/auth/me'" in browser
    assert "cookie.httpOnly" in browser


def test_first_run_browser_ci_keeps_baseline_mandatory_and_isolated() -> None:
    workflow = _read(WORKFLOW)
    smoke = _read(SMOKE)
    opt_in = workflow.split("FIRST_RUN_BROWSER_REQUESTED:", 1)[1].split("\n", 1)[0]
    assert "github.event_name == 'workflow_dispatch' && inputs.first_run_browser == true" in opt_in
    assert "github.event.pull_request.head.repo.full_name == github.repository" in opt_in
    assert "!github.event.pull_request.draft" in opt_in
    assert "contains(github.event.pull_request.labels.*.name, 'ci:first-run-browser')" in opt_in
    assert "default: false" in workflow.split("first_run_browser:", 1)[1].split("communications_browser:", 1)[0]
    baseline = workflow.split("      - name: Execute real production first boot", 1)[1].split("      - name:", 1)[0]
    assert "if:" not in baseline
    assert 'KAREN_SMOKE_FIRST_RUN_BROWSER_PROOF: "false"' in baseline
    assert 'KAREN_SMOKE_STANDALONE_TASK_PROOF: "true"' in baseline
    browser = workflow.split("      - name: Execute separate disposable first-run browser recovery", 1)[1].split("      - name:", 1)[0]
    assert "env.FIRST_RUN_BROWSER_REQUESTED == 'true'" in browser
    assert 'KAREN_SMOKE_FIRST_RUN_BROWSER_PROOF: "true"' in browser
    assert 'KAREN_SMOKE_STANDALONE_TASK_PROOF: "false"' in browser
    assert 'KAREN_SMOKE_COMMS_BROWSER_PROOF: "false"' in browser
    assert 'KAREN_SMOKE_API_IMAGE="$api_image" bash scripts/ci/production-first-boot-smoke.sh' in browser
    assert "continue-on-error" not in browser
    assert workflow.index("name: Execute real production first boot") < workflow.index("name: Execute separate disposable first-run browser recovery")
    assert workflow.index("name: Execute separate disposable first-run browser recovery") < workflow.index("name: Execute real production web boot")
    assert workflow.count("env.FIRST_RUN_BROWSER_REQUESTED == 'true'") == 3
    assert 'FIRST_BOOT_RESULT: ${{ needs.first-boot.result }}' in workflow
    assert workflow.count('      - "scripts/ci/first_run_browser_smoke.py"') == 2
    assert 'if [[ "${initial_owner_count}" != "0" ]]; then' in smoke
    assert smoke.index('initial_owner_count=') < smoke.index('scripts/ci/first_run_browser_smoke.py')
