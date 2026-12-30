"""P4B contract tests for Governed Web Search workflow capability steps."""

from __future__ import annotations

import copy
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_karen_engine.api_routes.automation.jobs import router as jobs_router
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.session import get_current_user, get_current_user_with_session_witness
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatRuntimeMetadata,
    ChatExecutionResult,
    ChatExecutionStatus,
)
from ai_karen_engine.persistence.repositories.automation_repository import compute_job_revision
from ai_karen_engine.services.automation.execution import ScheduledSourceClaim
from ai_karen_engine.services.automation.workflow_capabilities import (
    INTELLIGENT_SEARCH_CAPABILITY_ID,
    INTELLIGENT_SEARCH_INPUT_SCHEMA,
    INTELLIGENT_SEARCH_OUTPUT_SCHEMA,
    WorkflowCapabilityUnavailable,
    discover_native_workflow_capabilities,
    normalize_workflow_capability_config,
)
from ai_karen_engine.services.job_service import (
    JobExecutionError,
    JobService,
    JobTemplateExportUnavailable,
    get_job_service,
)
from ai_karen_engine.services.plugin_service import ExecutionStatus, PluginExecutionResult


def _user(*, roles: list[str] | None = None) -> UserData:
    return UserData(
        user_id="11111111-1111-4111-8111-111111111111",
        username="klocal",
        email="klocal@example.invalid",
        roles=roles if roles is not None else ["user"],
        permissions=["task_definition:create_own", "task_definition:execute_own"],
        tenant_id="22222222-2222-4222-8222-222222222222",
        is_active=True,
        is_verified=True,
    )


class _InMemoryJobRepo:
    """Minimal repository stub faithfully modeling automation_jobs + automation_tasks."""

    def __init__(self) -> None:
        self.tasks: dict[str, dict] = {}
        self.jobs: dict[str, dict] = {}
        self.step_events: list[dict] = []
        self.completed_calls: list[dict] = []

    async def get_task(self, task_id: str, tenant_id: str, *, created_by: str | None = None):
        return copy.deepcopy(self.tasks.get(task_id))

    async def create_job(self, *, tenant_id: str, created_by: str, record: dict):
        now = datetime.now(timezone.utc)
        stored = {
            **copy.deepcopy(record),
            "status": "Pending",
            "last_results": [],
            "last_error": None,
            "created_at": now,
            "updated_at": now,
        }
        stored["revision"] = compute_job_revision(stored)
        self.jobs[stored["id"]] = stored
        return copy.deepcopy(stored)

    async def update_job(self, job_id: str, tenant_id: str, *, created_by: str, expected_revision: str, updates: dict):
        existing = self.jobs.get(job_id)
        if existing is None:
            return None
        existing = {**existing, **copy.deepcopy(updates), "updated_at": datetime.now(timezone.utc)}
        existing["revision"] = compute_job_revision(existing)
        self.jobs[job_id] = existing
        return copy.deepcopy(existing)

    async def get_job(self, job_id: str, tenant_id: str, *, created_by: str | None = None):
        return copy.deepcopy(self.jobs.get(job_id))

    async def list_jobs(self, tenant_id: str, *, created_by: str | None = None):
        return [copy.deepcopy(j) for j in self.jobs.values()]

    async def mark_job_running(self, job_id: str, tenant_id: str, *, created_by: str, claim_token: str, **kwargs):
        job = self.jobs.get(job_id)
        if job is None:
            return None
        job["status"] = "Running"
        job["claim_token"] = claim_token
        return copy.deepcopy(job)

    async def renew_job_claim(self, *args, **kwargs):
        return True

    async def record_job_step(self, job_id: str, tenant_id: str, **kwargs):
        job = self.jobs[job_id]
        step = job["tasks"][kwargs["step_index"]]
        expected_ref = (
            step.get("capability_id")
            if step.get("step_kind") == "capability"
            else step.get("task_id")
        )
        assert kwargs["task_definition_id"] == expected_ref, "Step fence reference mismatch"
        self.step_events.append({"job_id": job_id, **kwargs})
        return True

    async def complete_job(self, job_id: str, tenant_id: str, *, status: str, results: list, last_error: str | None, **kwargs):
        job = self.jobs[job_id]
        job["status"] = status
        job["last_results"] = copy.deepcopy(results)
        job["last_error"] = last_error
        self.completed_calls.append({"job_id": job_id, "status": status, "results": copy.deepcopy(results), "last_error": last_error})
        return copy.deepcopy(job)


def _mock_plugin_service(*, enabled: bool = True, result_payload: dict | None = None, exec_status: ExecutionStatus = ExecutionStatus.COMPLETED, error_code: str | None = None):
    service = MagicMock()
    service.get_plugin_info = AsyncMock(
        return_value={"status": "enabled" if enabled else "disabled", "health": "healthy"}
    )
    service.execute_plugin = AsyncMock(
        return_value=PluginExecutionResult(
            request_id="req-1",
            plugin_name="intelligent-search",
            plugin_id="intelligent-search",
            status=exec_status,
            result=result_payload,
            error=None if exec_status is ExecutionStatus.COMPLETED else "search failed",
            error_code=error_code,
        )
    )
    return service


@pytest.mark.asyncio
async def test_discover_native_workflow_capabilities_reflects_live_eligibility():
    user = _user()
    enabled_plugins = _mock_plugin_service(enabled=True)
    disabled_plugins = _mock_plugin_service(enabled=False)

    with (
        patch("ai_karen_engine.services.automation.workflow_capabilities.local_only_mode_enabled", return_value=False),
        patch("ai_karen_engine.services.automation.workflow_capabilities.get_config_value", return_value={"searxng": {"enabled": True}}),
    ):
        available = await discover_native_workflow_capabilities(user, plugin_service=enabled_plugins)
        assert len(available) == 1
        desc = available[0]
        assert desc.capability_id == INTELLIGENT_SEARCH_CAPABILITY_ID
        assert desc.supported is True
        assert desc.requires_approval is False
        assert desc.input_schema == INTELLIGENT_SEARCH_INPUT_SCHEMA
        assert desc.output_schema == INTELLIGENT_SEARCH_OUTPUT_SCHEMA

        disabled = await discover_native_workflow_capabilities(user, plugin_service=disabled_plugins)
        assert disabled[0].supported is False

    with (
        patch("ai_karen_engine.services.automation.workflow_capabilities.local_only_mode_enabled", return_value=True),
        patch("ai_karen_engine.services.automation.workflow_capabilities.get_config_value", return_value={"searxng": {"enabled": True}}),
    ):
        local_only = await discover_native_workflow_capabilities(user, plugin_service=enabled_plugins)
        assert local_only[0].supported is False


def test_normalize_search_capability_config_validates_schema_and_weather_bounds():
    valid = normalize_workflow_capability_config(
        INTELLIGENT_SEARCH_CAPABILITY_ID,
        {
            "query": "  Jamaica   news  ",
            "mode": "news",
            "max_urls": 3,
            "time_range": "day",
            "allowed_domains": ["jamaica-gleaner.com", "jamaica-gleaner.com"],
        },
    )
    assert valid == {
        "query": "Jamaica news",
        "mode": "news",
        "max_urls": 3,
        "time_range": "day",
        "allowed_domains": ["jamaica-gleaner.com"],
    }

    with pytest.raises(ValueError, match="non-empty query"):
        normalize_workflow_capability_config(INTELLIGENT_SEARCH_CAPABILITY_ID, {"query": "   "})

    with pytest.raises(ValueError, match="Unsupported"):
        normalize_workflow_capability_config(INTELLIGENT_SEARCH_CAPABILITY_ID, {"query": "x", "unknown": 1})

    with pytest.raises(ValueError, match="Unsupported search mode"):
        normalize_workflow_capability_config(
            INTELLIGENT_SEARCH_CAPABILITY_ID,
            {"query": "Kingston", "mode": "weather"},
        )


@pytest.mark.asyncio
async def test_positive_vertical_slice_search_step_chains_into_saved_task_via_kas02_bindings():
    repo = _InMemoryJobRepo()
    repo.tasks["task-briefing"] = {
        "id": "task-briefing",
        "name": "Briefing Synthesizer",
        "description": "Summarize verified news sources",
        "primaryAgent": "research",
        "primaryAgentInstructions": "Synthesize the bound sources.",
        "acceptanceCriteria": "",
        "verificationContract": {},
    }
    search_payload = {
        "query": "Jamaica news",
        "mode": "news",
        "status": "ok",
        "success": True,
        "can_execute": True,
        "provider": "searxng",
        "summary": "Found 2 Jamaica news reports via searxng.",
        "sources": [
            {
                "id": "src-1",
                "title": "Jamaica Observer Headline",
                "url": "https://www.jamaicaobserver.com/article-1",
                "domain": "www.jamaicaobserver.com",
                "snippet": "Latest Kingston economic update.",
                "publishedDate": "2026-12-30",
                "search_provider": "searxng",
                "evidence_level": "fetched_page",
            }
        ],
        "citations": [{"url": "https://www.jamaicaobserver.com/article-1", "title": "Jamaica Observer Headline"}],
        "metadata": {"provider": "searxng", "degraded": False},
    }
    plugin_service = _mock_plugin_service(enabled=True, result_payload=search_payload)
    service = JobService(repository=repo, plugin_service=plugin_service)
    user = _user()

    captured_bound_inputs: list[dict] = []

    async def _fake_execute_task(inline_task, *, user, request_id, correlation_id, bound_inputs=None):
        captured_bound_inputs.append(copy.deepcopy(bound_inputs or {}))
        return ChatExecutionResult(
            answer="Daily Jamaica briefing compiled from verified sources.",
            status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(
                correlation_id=correlation_id,
                actual_provider="ollama",
                actual_model="qwen2.5:latest",
                degraded_mode=False,
            ),
        )

    with (
        patch("ai_karen_engine.services.job_service.assert_legacy_job_cutover_complete"),
        patch("ai_karen_engine.services.job_service.owned_execution_authorizer", return_value=AsyncMock()),
        patch("ai_karen_engine.services.job_service.execute_task_definition", side_effect=_fake_execute_task),
        patch("ai_karen_engine.services.automation.workflow_capabilities.local_only_mode_enabled", return_value=False),
        patch("ai_karen_engine.services.automation.workflow_capabilities.get_config_value", return_value={"searxng": {"enabled": True}}),
    ):
        created = await service.create_job(
            {
                "name": "Daily Jamaica News Briefing",
                "description": "Search news then synthesize briefing",
                "tasks": [
                    {
                        "step_kind": "capability",
                        "provider_id": "karen-jobs",
                        "capability_id": INTELLIGENT_SEARCH_CAPABILITY_ID,
                        "config": {"query": "Jamaica news", "mode": "news", "max_urls": 3},
                    },
                    {
                        "task_id": "task-briefing",
                        "instructions": "Write 3 concise bullets.",
                        "inputs": [
                            {
                                "name": "news_sources",
                                "type": "array",
                                "source": {"step": 0, "field": "sources"},
                                "required": True,
                            },
                            {
                                "name": "search_provider",
                                "type": "string",
                                "source": {"step": 0, "field": "structured", "path": "provider"},
                                "required": True,
                            },
                        ],
                    },
                ],
            },
            user_context=user,
        )

        # Reload preserves discriminated capability step without synthetic task_id
        reloaded = await service.get_job(created["id"], user)
        assert reloaded is not None
        assert reloaded["tasks"][0]["step_kind"] == "capability"
        assert reloaded["tasks"][0]["capability_id"] == INTELLIGENT_SEARCH_CAPABILITY_ID
        assert "task_id" not in reloaded["tasks"][0]
        assert reloaded["tasks"][0]["config"] == {"query": "Jamaica news", "mode": "news", "max_urls": 3}

        outcome = await service.execute_job(created["id"], user, idempotency_key=uuid.uuid4())
        assert outcome["status"] == "Success"
        assert len(outcome["results"]) == 2

        search_receipt = outcome["results"][0]
        assert search_receipt["step_kind"] == "capability"
        assert search_receipt["capability_id"] == INTELLIGENT_SEARCH_CAPABILITY_ID
        assert search_receipt["accepted"] is True
        assert search_receipt["actual_provider"] == "searxng"
        assert search_receipt["source_count"] == 1
        assert search_receipt["machine_verification"]["status"] == "passed"

        # Downstream saved task received the live verified sources + structured provider via KAS-02
        assert len(captured_bound_inputs) == 1
        assert captured_bound_inputs[0]["search_provider"] == "searxng"
        assert captured_bound_inputs[0]["news_sources"][0]["url"] == "https://www.jamaicaobserver.com/article-1"
        assert len(outcome["results"][1]["input_bindings"]) == 2

        # Claim-fenced dispatch + observed step events recorded for both steps
        assert [(e["step_index"], e["phase"], e["task_definition_id"]) for e in repo.step_events] == [
            (0, "dispatch", INTELLIGENT_SEARCH_CAPABILITY_ID),
            (0, "observed", INTELLIGENT_SEARCH_CAPABILITY_ID),
            (1, "dispatch", "task-briefing"),
            (1, "observed", "task-briefing"),
        ]


@pytest.mark.asyncio
async def test_negative_eligibility_drift_blocks_dispatch_without_calling_plugin():
    repo = _InMemoryJobRepo()
    plugin_service = _mock_plugin_service(enabled=True)
    service = JobService(repository=repo, plugin_service=plugin_service)
    user = _user()

    with (
        patch("ai_karen_engine.services.job_service.assert_legacy_job_cutover_complete"),
        patch("ai_karen_engine.services.job_service.owned_execution_authorizer", return_value=AsyncMock()),
        patch("ai_karen_engine.services.automation.workflow_capabilities.local_only_mode_enabled", return_value=False),
        patch("ai_karen_engine.services.automation.workflow_capabilities.get_config_value", return_value={"searxng": {"enabled": True}}),
    ):
        created = await service.create_job(
            {
                "name": "Search Drift Test",
                "description": "Saved while search enabled",
                "tasks": [
                    {
                        "step_kind": "capability",
                        "capability_id": INTELLIGENT_SEARCH_CAPABILITY_ID,
                        "config": {"query": "Jamaica news", "mode": "news"},
                    }
                ],
            },
            user_context=user,
        )

    # Operator enables local-only mode AFTER save and BEFORE dispatch
    with (
        patch("ai_karen_engine.services.job_service.assert_legacy_job_cutover_complete"),
        patch("ai_karen_engine.services.job_service.owned_execution_authorizer", return_value=AsyncMock()),
        patch("ai_karen_engine.services.automation.workflow_capabilities.local_only_mode_enabled", return_value=True),
        patch("ai_karen_engine.services.automation.workflow_capabilities.get_config_value", return_value={"searxng": {"enabled": True}}),
    ):
        with pytest.raises(WorkflowCapabilityUnavailable) as exc_info:
            await service.execute_job(created["id"], user, idempotency_key=uuid.uuid4())
        assert exc_info.value.reason_code == "local_only_mode_enabled"

    # Zero plugin/network calls occurred and truthful Failed status persisted
    plugin_service.execute_plugin.assert_not_awaited()
    assert repo.completed_calls[-1]["status"] == "Failed"
    assert repo.completed_calls[-1]["last_error"] == "WorkflowCapabilityUnavailable"


@pytest.mark.asyncio
async def test_negative_empty_search_result_fails_step_truthfully():
    repo = _InMemoryJobRepo()
    empty_payload = {
        "query": "nonexistent query",
        "mode": "news",
        "status": "no_results",
        "success": False,
        "can_execute": False,
        "provider": "searxng",
        "sources": [],
        "citations": [],
        "metadata": {"provider": "searxng", "degraded": True},
    }
    plugin_service = _mock_plugin_service(enabled=True, result_payload=empty_payload)
    service = JobService(repository=repo, plugin_service=plugin_service)
    user = _user()

    with (
        patch("ai_karen_engine.services.job_service.assert_legacy_job_cutover_complete"),
        patch("ai_karen_engine.services.job_service.owned_execution_authorizer", return_value=AsyncMock()),
        patch("ai_karen_engine.services.automation.workflow_capabilities.local_only_mode_enabled", return_value=False),
        patch("ai_karen_engine.services.automation.workflow_capabilities.get_config_value", return_value={"searxng": {"enabled": True}}),
    ):
        created = await service.create_job(
            {
                "name": "Empty Search",
                "description": "Must fail when no sources returned",
                "tasks": [
                    {
                        "step_kind": "capability",
                        "capability_id": INTELLIGENT_SEARCH_CAPABILITY_ID,
                        "config": {"query": "nonexistent query", "mode": "news"},
                    }
                ],
            },
            user_context=user,
        )
        with pytest.raises(JobExecutionError):
            await service.execute_job(created["id"], user, idempotency_key=uuid.uuid4())

    assert repo.completed_calls[-1]["status"] == "Failed"
    step_result = repo.completed_calls[-1]["results"][0]
    assert step_result["success"] is False
    assert step_result["accepted"] is False
    assert step_result["status"] == "error"


@pytest.mark.asyncio
async def test_capability_job_blocks_scheduled_execution_and_task_template_export():
    repo = _InMemoryJobRepo()
    plugin_service = _mock_plugin_service(enabled=True)
    service = JobService(repository=repo, plugin_service=plugin_service)
    user = _user()

    with (
        patch("ai_karen_engine.services.job_service.assert_legacy_job_cutover_complete"),
        patch("ai_karen_engine.services.automation.workflow_capabilities.local_only_mode_enabled", return_value=False),
        patch("ai_karen_engine.services.automation.workflow_capabilities.get_config_value", return_value={"searxng": {"enabled": True}}),
    ):
        created = await service.create_job(
            {
                "name": "Search Manual Only",
                "description": "Manual only in P4B",
                "tasks": [
                    {
                        "step_kind": "capability",
                        "capability_id": INTELLIGENT_SEARCH_CAPABILITY_ID,
                        "config": {"query": "Jamaica news", "mode": "news"},
                    }
                ],
            },
            user_context=user,
        )
        with pytest.raises(JobTemplateExportUnavailable):
            await service.export_job_template(created["id"], user_context=user)

        claim = ScheduledSourceClaim(kind="cron", row_id="cron-1", claim_token=str(uuid.uuid4()))
        with pytest.raises(WorkflowCapabilityUnavailable) as exc_info:
            await service.execute_scheduled_job(
                created["id"],
                user=user,
                occurrence_key=uuid.uuid5(uuid.NAMESPACE_URL, "test:occ:1"),
                source_claim=claim,
            )
        assert exc_info.value.reason_code == "scheduled_capability_unqualified"


@pytest.mark.asyncio
async def test_saved_task_compatibility_unchanged_without_step_kind():
    repo = _InMemoryJobRepo()
    repo.tasks["t-legacy"] = {
        "id": "t-legacy",
        "name": "Legacy Saved Task",
        "description": "Classic saved task",
        "primaryAgent": "research",
        "primaryAgentInstructions": "Do work.",
        "acceptanceCriteria": "",
        "verificationContract": {},
    }
    service = JobService(repository=repo, plugin_service=_mock_plugin_service(enabled=False))
    user = _user()

    with patch("ai_karen_engine.services.job_service.assert_legacy_job_cutover_complete"):
        created = await service.create_job(
            {
                "name": "Classic Saved Task Job",
                "description": "No step_kind supplied",
                "tasks": [{"task_id": "t-legacy", "instructions": "Run cleanly"}],
            },
            user_context=user,
        )
        assert created["tasks"][0]["task_id"] == "t-legacy"
        exported = await service.export_job_template(created["id"], user_context=user)
        assert exported["kind"] == "karen.job-template"
        assert exported["steps"][0]["task"] == "Legacy Saved Task"


def test_jobs_api_rejects_mixed_step_fields_and_maps_capability_unavailable_409():
    app = FastAPI()
    app.include_router(jobs_router, prefix="/api")
    user = _user()
    mock_service = MagicMock(spec=JobService)
    mock_service.create_job = AsyncMock(
        side_effect=WorkflowCapabilityUnavailable("local_only_mode_enabled", "Local-only mode active")
    )
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_user_with_session_witness] = lambda: user
    app.dependency_overrides[get_job_service] = lambda: mock_service

    client = TestClient(app)

    # Mutual exclusivity: capability step cannot carry task_id
    bad = client.post(
        "/api/automation/jobs/",
        json={
            "name": "Invalid Step",
            "description": "Has both",
            "tasks": [
                {
                    "step_kind": "capability",
                    "task_id": "t-1",
                    "capability_id": INTELLIGENT_SEARCH_CAPABILITY_ID,
                    "config": {"query": "test"},
                }
            ],
        },
    )
    assert bad.status_code == 422

    # Valid capability payload encountering unavailable capability maps cleanly to HTTP 409
    unavailable = client.post(
        "/api/automation/jobs/",
        json={
            "name": "Blocked Search",
            "description": "Capability disabled",
            "tasks": [
                {
                    "step_kind": "capability",
                    "capability_id": INTELLIGENT_SEARCH_CAPABILITY_ID,
                    "config": {"query": "Jamaica news", "mode": "news"},
                }
            ],
        },
    )
    assert unavailable.status_code == 409
    assert unavailable.json()["detail"]["code"] == "workflow_capability_unavailable"
    assert unavailable.json()["detail"]["reason"] == "local_only_mode_enabled"


@pytest.mark.asyncio
async def test_capability_step_rejects_unconsumable_bindings_and_revalidates_bound_query():
    repo = _InMemoryJobRepo()
    repo.tasks["t-topic"] = {
        "id": "t-topic",
        "name": "Topic Picker",
        "description": "Produces search topic",
        "primaryAgent": "research",
        "primaryAgentInstructions": "Return one topic.",
        "acceptanceCriteria": "",
        "verificationContract": {},
    }
    plugin_service = _mock_plugin_service(enabled=True)
    service = JobService(repository=repo, plugin_service=plugin_service)
    user = _user()

    with (
        patch("ai_karen_engine.services.job_service.assert_legacy_job_cutover_complete"),
        patch("ai_karen_engine.services.automation.workflow_capabilities.local_only_mode_enabled", return_value=False),
        patch("ai_karen_engine.services.automation.workflow_capabilities.get_config_value", return_value={"searxng": {"enabled": True}}),
    ):
        # Unsupported binding name ("mode") must fail closed at save time
        with pytest.raises(ValueError, match="cannot consume bound input 'mode'"):
            await service.create_job(
                {
                    "name": "Bad Mode Binding",
                    "description": "Should fail",
                    "tasks": [
                        {"task_id": "t-topic"},
                        {
                            "step_kind": "capability",
                            "capability_id": INTELLIGENT_SEARCH_CAPABILITY_ID,
                            "config": {"query": "fallback", "mode": "news"},
                            "inputs": [
                                {
                                    "name": "mode",
                                    "type": "string",
                                    "source": {"step": 0, "field": "answer"},
                                    "required": True,
                                }
                            ],
                        },
                    ],
                },
                user_context=user,
            )

        # Array-valued binding named "query" must fail closed at save time
        with pytest.raises(ValueError, match="bound input 'query' must have type 'string'"):
            await service.create_job(
                {
                    "name": "Bad Query Type Binding",
                    "description": "Should fail",
                    "tasks": [
                        {"task_id": "t-topic"},
                        {
                            "step_kind": "capability",
                            "capability_id": INTELLIGENT_SEARCH_CAPABILITY_ID,
                            "config": {"query": "fallback", "mode": "news"},
                            "inputs": [
                                {
                                    "name": "query",
                                    "type": "array",
                                    "source": {"step": 0, "field": "sources"},
                                    "required": True,
                                }
                            ],
                        },
                    ],
                },
                user_context=user,
            )

        # Valid string "query" binding is accepted on save, and an invalid runtime value
        # (e.g. > 500 chars) fails closed instead of silently falling back to saved config
        created = await service.create_job(
            {
                "name": "Bound Query Revalidation",
                "description": "Revalidates runtime bound query",
                "tasks": [
                    {"task_id": "t-topic"},
                    {
                        "step_kind": "capability",
                        "capability_id": INTELLIGENT_SEARCH_CAPABILITY_ID,
                        "config": {"query": "fallback", "mode": "news"},
                        "inputs": [
                            {
                                "name": "query",
                                "type": "string",
                                "source": {"step": 0, "field": "answer"},
                                "required": True,
                            }
                        ],
                    },
                ],
            },
            user_context=user,
        )

    async def _overlong_topic(inline_task, *, user, request_id, correlation_id, bound_inputs=None):
        return ChatExecutionResult(
            answer="x" * 600,
            status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id, degraded_mode=False),
        )

    with (
        patch("ai_karen_engine.services.job_service.assert_legacy_job_cutover_complete"),
        patch("ai_karen_engine.services.job_service.owned_execution_authorizer", return_value=AsyncMock()),
        patch("ai_karen_engine.services.job_service.execute_task_definition", side_effect=_overlong_topic),
        patch("ai_karen_engine.services.automation.workflow_capabilities.local_only_mode_enabled", return_value=False),
        patch("ai_karen_engine.services.automation.workflow_capabilities.get_config_value", return_value={"searxng": {"enabled": True}}),
    ):
        with pytest.raises(JobExecutionError, match="bound capability input is invalid"):
            await service.execute_job(created["id"], user, idempotency_key=uuid.uuid4())
    plugin_service.execute_plugin.assert_not_awaited()



def test_search_options_are_sent_in_dispatcher_context():
    from ai_karen_engine.services.automation.workflow_capabilities import (
        _search_parameters_from_config,
    )

    options = {
        "max_urls": 3,
        "time_range": "week",
        "allowed_domains": ["example.org"],
        "blocked_domains": ["ads.example.org"],
    }
    assert _search_parameters_from_config(
        {"query": "Jamaica news", "mode": "news", **options}
    ) == {"query": "Jamaica news", "mode": "news", "context": options}


@pytest.mark.asyncio
async def test_search_options_propagate_through_real_news_handler():
    import importlib.util
    from pathlib import Path
    from ai_karen_engine.extensions.platform.core.host.base import ExtensionContext
    from ai_karen_engine.services.automation.workflow_capabilities import (
        _search_parameters_from_config,
    )

    plugin_dir = (
        Path(__file__).resolve().parents[3]
        / "src" / "ai_karen_engine" / "extensions" / "plugins" / "intelligent-search"
    )
    handlers_dir = plugin_dir / "handlers"
    base_spec = importlib.util.spec_from_file_location(
        "intelligent_search_handlers.base", handlers_dir / "base.py"
    )
    assert base_spec and base_spec.loader
    import sys, types

    module_names = (
        "intelligent_search_handlers",
        "intelligent_search_handlers.base",
        "intelligent_search_handlers.news_handler",
    )
    previous_modules = {name: sys.modules.get(name) for name in module_names}
    try:
        pkg = types.ModuleType("intelligent_search_handlers")
        pkg.__path__ = [str(handlers_dir)]
        sys.modules["intelligent_search_handlers"] = pkg
        base_mod = importlib.util.module_from_spec(base_spec)
        sys.modules["intelligent_search_handlers.base"] = base_mod
        base_spec.loader.exec_module(base_mod)

        news_spec = importlib.util.spec_from_file_location(
            "intelligent_search_handlers.news_handler", handlers_dir / "news_handler.py"
        )
        assert news_spec and news_spec.loader
        news_mod = importlib.util.module_from_spec(news_spec)
        sys.modules["intelligent_search_handlers.news_handler"] = news_mod
        news_spec.loader.exec_module(news_mod)

        manifest = SimpleNamespace(
            id="intelligent-search",
            name="intelligent-search",
            settings={},
            rbac=SimpleNamespace(default_enabled=True),
        )
        handler = news_mod.NewsHandler(
            manifest,
            ExtensionContext(plugin_router=None, db_session=None, app_instance=None),
        )
        params = _search_parameters_from_config(
            {
                "query": "Jamaica news",
                "mode": "news",
                "max_urls": 3,
                "time_range": "week",
                "allowed_domains": ["jamaica-gleaner.com"],
                "blocked_domains": ["ads.example.org"],
            }
        )
        prepared = await handler.prepare(params["query"], params["context"])
        assert prepared["max_urls"] == 3
        assert prepared["time_policy"]["time_range"] == "week"
        assert prepared["domain_policy"]["allowed_domains"] == ["jamaica-gleaner.com"]
        assert prepared["domain_policy"]["blocked_domains"] == ["ads.example.org"]
    finally:
        for name, previous in previous_modules.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous

