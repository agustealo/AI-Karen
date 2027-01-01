"""Job runtime ownership uses the canonical task execution authority."""
from __future__ import annotations

import asyncio
import uuid

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext, ChatExecutionResult, ChatExecutionStatus, ChatRuntimeMetadata,
)
from ai_karen_engine.services import job_service
from ai_karen_engine.services.automation import execution


class Repository:
    def __init__(self):
        self.claim = None
        self.finished = []
        self.renewals = 0
        self.steps = [{"task_id": "task-first"},
                      {"task_id": "task-second"}]
        self.task_definitions = {
            "task-first": {
                "id": "task-first", "name": "First", "description": "First saved task",
                "primaryAgent": "assistant", "primaryAgentInstructions": "",
                "taskType": "saved_task", "subAgents": [],
            },
            "task-second": {
                "id": "task-second", "name": "Second", "description": "Second saved task",
                "primaryAgent": "assistant", "primaryAgentInstructions": "",
                "taskType": "saved_task", "subAgents": [],
            },
        }
        self.created_job = None
        self.lose = False
        self.consumed = {}
        self.events = []
        self.verification_evidence = {}
        self.binding_evidence = {}
        self.dispatched_contracts = {}
        self.fail_observation = False

    def in_transaction(self):
        # Repository methods pass this fixture as the active SQL transaction.
        return True

    async def get_job(self, job_id, tenant_id, *, created_by):
        return {"id": job_id}

    async def get_task(self, task_id, tenant_id, *, created_by):
        return self.task_definitions.get(task_id)

    async def create_job(self, *, tenant_id, created_by, record):
        self.created_job = record
        return {
            **record,
            "status": "Pending",
            "last_results": [],
            "last_run": None,
            "last_error": None,
            "created_at": None,
            "updated_at": None,
            "created_by": created_by,
            "tenant_id": tenant_id,
        }

    async def mark_job_running(self, job_id, tenant_id, *, created_by, claim_token,
                               lease_seconds, authorize_claim, idempotency_key, authorize_source=None):
        await authorize_claim(self)
        if authorize_source is not None:
            await authorize_source(self)
            await authorize_source(self)
        if idempotency_key in self.consumed:
            raise execution.TaskExecutionRequestConflict(
                execution_id=self.consumed[idempotency_key],
            )
        if self.claim is not None:
            return None
        self.claim = claim_token
        self.consumed[idempotency_key] = claim_token
        return {"id": job_id, "tasks": self.steps}

    async def renew_job_claim(self, job_id, tenant_id, *, created_by, claim_token,
                              lease_seconds, authorize_claim):
        await authorize_claim(self)
        self.renewals += 1
        return self.claim == claim_token and not self.lose

    async def record_job_step(self, job_id, tenant_id, *, created_by, claim_token,
                              step_index, phase, task_definition_id, runtime_status=None,
                              runtime_completed=None, authorize_start=None,
                              verification_contract_sha256=None, machine_verification=None,
                              input_bindings=None):
        if authorize_start is not None:
            await authorize_start(self)
        if self.claim != claim_token or self.lose:
            return False
        allowed = {self.steps[step_index]["task_id"]}
        if self.steps[step_index].get("when") is not None:
            allowed.add(self.steps[step_index].get("else_task_id"))
        assert task_definition_id in allowed
        if phase == "observed" and self.fail_observation:
            raise RuntimeError("journal unavailable")
        if phase == "dispatch":
            self.dispatched_contracts[step_index] = verification_contract_sha256
        else:
            assert machine_verification.get("contract_sha256") == self.dispatched_contracts[step_index]
            self.verification_evidence[step_index] = machine_verification
            self.binding_evidence[step_index] = input_bindings or []
        self.events.append((step_index, phase, runtime_completed))
        return True

    async def complete_job(self, job_id, tenant_id, *, created_by, claim_token,
                           status, results, last_error, authorize_success):
        if status == "Success":
            assert authorize_success is not None
            await authorize_success(self)
        if self.claim != claim_token or self.lose:
            return None
        self.finished.append((status, list(results), last_error))
        self.claim = None
        return {"id": job_id, "status": status}


@pytest.fixture
def job(monkeypatch):
    repo = Repository()
    monkeypatch.setattr(job_service.JobService, "_assert_legacy_cutover", staticmethod(lambda: None))
    service = job_service.JobService(repository=repo)
    user = UserData(user_id=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), roles=["user"])
    return service, repo, user


@pytest.mark.asyncio
async def test_create_job_persists_owner_scoped_task_references(job, monkeypatch):
    service, repo, user = job
    result = await service.create_job(
        {
            "name": "Morning sequence",
            "description": "Run two saved tasks",
            "tasks": [
                {
                    "task_id": "task-first",
                    "name": "client-forged-name",
                    "agent": "client-forged-agent",
                    "instructions": "Use the approved local source",
                },
                {"task_id": "task-second"},
            ],
        },
        user_context=user,
    )

    assert repo.created_job["tasks"] == [
        {
            "task_id": "task-first",
            "instructions": "Use the approved local source",
        },
        {"task_id": "task-second", "instructions": ""},
    ]
    assert result["tasks"][0]["task_id"] == "task-first"
    assert result["tasks"][0]["name"] == "First"
    assert result["tasks"][0]["primaryAgent"] == "assistant"


@pytest.mark.asyncio
async def test_hydrate_job_resolves_saved_definition_instructions_and_not_inline_fallback(job):
    service, repo, user = job
    repo.task_definitions["task-first"]["primaryAgentInstructions"] = "Saved instructions"
    record = {
        "id": "job-a",
        "name": "Saved sequence",
        "description": "Use durable task definitions",
        "tasks": [{"task_id": "task-first"}, {"task_id": "task-missing", "name": "Forged"}],
        "trigger": "Manual Run",
    }

    hydrated = await service._hydrate_job(record, user=user)

    assert hydrated["tasks"] == [
        {
            "task_id": "task-first",
            "name": "First",
            "primaryAgent": "assistant",
            "instructions": "Saved instructions",
        },
        {
            "task_id": "task-missing",
            "name": "Unavailable task",
            "primaryAgent": None,
            "instructions": None,
        },
    ]


@pytest.mark.asyncio
async def test_create_job_rejects_missing_or_unknown_task_reference(job):
    service, repo, user = job
    with pytest.raises(ValueError, match="must reference a saved task definition"):
        await service.create_job(
            {
                "name": "Invalid sequence",
                "description": "No task ID",
                "tasks": [{"name": "not a reference"}],
            },
            user_context=user,
        )
    with pytest.raises(ValueError, match="not found or unavailable"):
        await service.create_job(
            {
                "name": "Invalid sequence",
                "description": "Unknown task ID",
                "tasks": [{"task_id": "task-missing"}],
            },
            user_context=user,
        )
    assert repo.created_job is None


_VERIFICATION_CONTRACT = {
    "version": "structured-output.v1",
    "schema": {"type": "object", "properties": {"approved": {"type": "boolean"}}, "required": ["approved"]},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("content,accepted", [(None, False), ({"approved": "yes"}, False), ({"approved": True}, True)])
async def test_machine_verification_gates_sequence_and_preserves_runtime_truth(job, monkeypatch, content, accepted):
    service, repo, user = job
    repo.task_definitions["task-first"]["verificationContract"] = _VERIFICATION_CONTRACT
    invoked = []

    async def authorize(context, *, db_session):
        assert db_session is repo

    async def runtime(task, *, user, request_id, correlation_id):
        invoked.append(task["id"])
        return ChatExecutionResult(answer="done", status=ChatExecutionStatus.OK,
            structured_content=content, metadata=ChatRuntimeMetadata(correlation_id=correlation_id))

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    if accepted:
        result = await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
        assert result["status"] == "Success" and result["independently_verified"] is False
        assert len(invoked) == 2
    else:
        with pytest.raises(job_service.JobVerificationFailed):
            await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
        assert invoked == ["job-a:step:0"]
    status, results, failure = repo.finished[0]
    assert status == ("Success" if accepted else "Failed")
    assert results[0]["success"] is True  # runtime actually completed
    assert results[0]["accepted"] is accepted
    assert results[0]["machine_verification"] == repo.verification_evidence[0]
    assert results[0]["machine_verification"]["status"] == ("passed" if accepted else "failed")
    assert repo.events[1] == (0, "observed", True)
    assert failure == (None if accepted else "JobVerificationFailed")


_CONDITION_CONTRACT = {
    "version": "structured-output.v1",
    "schema": {"type": "object", "properties": {"ready": {"type": "boolean"}}, "required": ["ready"], "additionalProperties": False},
}


def _install_conditional_tasks(repo):
    for task_id, name in (("task-source", "Source"), ("task-primary", "Primary"), ("task-alt", "Alternate")):
        repo.task_definitions[task_id] = {
            "id": task_id, "name": name, "description": name, "primaryAgent": "assistant",
            "primaryAgentInstructions": "", "taskType": "saved_task", "subAgents": [],
        }
    repo.task_definitions["task-source"]["verificationContract"] = _CONDITION_CONTRACT
    repo.steps = [
        {"task_id": "task-source"},
        {
            "task_id": "task-primary",
            "when": {"source_step": 0, "field": "ready", "equals": True},
            "else_task_id": "task-alt",
        },
    ]


@pytest.mark.asyncio
async def test_conditional_creation_requires_a_qualified_task_runtime(job, monkeypatch):
    """The conditional surface stays gated until verified structured output is demonstrated."""
    service, repo, user = job
    _install_conditional_tasks(repo)
    with pytest.raises(job_service.JobConditionsNotQualified):
        await service.create_job(
            {"name": "Cond", "description": "Cond", "tasks": repo.steps},
            user_context=user,
        )
    assert repo.created_job is None

    monkeypatch.setattr(job_service, "task_structured_output_qualified", lambda: True)
    record = await service.create_job(
        {"name": "Cond", "description": "Cond", "tasks": repo.steps},
        user_context=user,
    )
    assert record is not None
    persisted = repo.created_job["tasks"]
    assert persisted[1]["when"] == {"source_step": 0, "field": "ready", "equals": True}
    assert persisted[1]["else_task_id"] == "task-alt"


@pytest.mark.asyncio
@pytest.mark.parametrize("ready,chosen", [(True, "task-primary"), (False, "task-alt")])
async def test_conditional_step_dispatches_only_the_selected_branch(job, monkeypatch, ready, chosen):
    """True selects the primary task, false selects the declared alternate, and never both."""
    service, repo, user = job
    _install_conditional_tasks(repo)
    dispatched = []

    async def authorize(context, *, db_session):
        assert db_session is repo

    async def runtime(task, *, user, request_id, correlation_id):
        name = task.get("name")
        dispatched.append(name)
        content = {"ready": ready} if name == "Source" else {}
        return ChatExecutionResult(answer="done", status=ChatExecutionStatus.OK,
            structured_content=content, metadata=ChatRuntimeMetadata(correlation_id=correlation_id))

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    result = await service.execute_job("job-cond", user, idempotency_key=uuid.uuid4())
    assert result["status"] == "Success"
    expected_branch = "Primary" if ready else "Alternate"
    assert dispatched == ["Source", expected_branch]
    assert ("Alternate" if ready else "Primary") not in dispatched
    status, results, failure = repo.finished[0]
    assert status == "Success" and failure is None
    assert [row["task_definition_id"] for row in results] == ["task-source", chosen]


@pytest.mark.asyncio
async def test_unverified_condition_source_stops_before_the_branch(job, monkeypatch):
    """A missing structured output is an error: neither branch may dispatch."""
    service, repo, user = job
    _install_conditional_tasks(repo)
    dispatched = []

    async def authorize(context, *, db_session):
        assert db_session is repo

    async def runtime(task, *, user, request_id, correlation_id):
        dispatched.append(task.get("name"))
        return ChatExecutionResult(answer="done", status=ChatExecutionStatus.OK,
            structured_content={}, metadata=ChatRuntimeMetadata(correlation_id=correlation_id))

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    with pytest.raises(job_service.JobVerificationFailed):
        await service.execute_job("job-cond", user, idempotency_key=uuid.uuid4())
    assert dispatched == ["Source"]
    status, results, failure = repo.finished[0]
    assert status == "Failed" and failure == "JobVerificationFailed"
    assert len(results) == 1 and results[0]["task_definition_id"] == "task-source"


@pytest.mark.asyncio
async def test_review_required_task_rejected_at_create_and_before_any_dispatch(job, monkeypatch):
    service, repo, user = job
    repo.task_definitions["task-second"]["acceptanceCriteria"] = "Human acceptance required"
    with pytest.raises(job_service.JobReviewRequired):
        await service.create_job({"name": "Review chain", "description": "Two steps", "tasks": repo.steps}, user_context=user)
    assert repo.created_job is None

    async def authorize(context, *, db_session):
        assert db_session is repo

    async def runtime(*args, **kwargs):
        pytest.fail("A review-required chain must not dispatch even its first step")

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    with pytest.raises(job_service.JobReviewRequired):
        await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
    assert repo.events == [] and repo.finished == [("Failed", [], "JobReviewRequired")]


@pytest.mark.asyncio
async def test_invalid_stored_verification_contract_blocks_entire_sequence(job, monkeypatch):
    service, repo, user = job
    repo.task_definitions["task-second"]["verificationContract"] = {"version": "unknown", "schema": {}}

    async def authorize(context, *, db_session):
        assert db_session is repo

    async def runtime(*args, **kwargs):
        pytest.fail("An invalid stored contract must be rejected before any dispatch")

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    with pytest.raises(job_service.JobVerificationContractInvalid):
        await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
    assert repo.events == [] and repo.finished == [("Failed", [], "JobVerificationContractInvalid")]


@pytest.mark.asyncio
async def test_saved_verification_snapshot_not_changed_by_runtime_payload_mutation(job, monkeypatch):
    service, repo, user = job
    repo.task_definitions["task-first"]["verificationContract"] = _VERIFICATION_CONTRACT

    async def authorize(context, *, db_session):
        assert db_session is repo

    async def runtime(task, *, user, request_id, correlation_id):
        assert task["id"] == "job-a:step:0"
        task["verificationContract"]["schema"]["required"].clear()
        return ChatExecutionResult(answer="plain success claim", status=ChatExecutionStatus.OK,
            structured_content={"unrelated": True}, metadata=ChatRuntimeMetadata(correlation_id=correlation_id))

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    with pytest.raises(job_service.JobVerificationFailed):
        await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
    assert repo.verification_evidence[0]["reason"] == "schema_mismatch"
    assert repo.task_definitions["task-first"]["verificationContract"]["schema"]["required"] == ["approved"]


@pytest.mark.asyncio
async def test_task_changed_to_require_review_after_preflight_stops_before_next_step(job, monkeypatch):
    service, repo, user = job

    async def authorize(context, *, db_session):
        assert db_session is repo

    async def runtime(task, *, user, request_id, correlation_id):
        assert task["id"] == "job-a:step:0"
        repo.task_definitions["task-second"]["acceptanceCriteria"] = "New human review"
        return ChatExecutionResult(answer="done", status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id))

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    with pytest.raises(job_service.JobReviewRequired):
        await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
    assert repo.events == [(0, "dispatch", None), (0, "observed", True)]
    assert repo.finished[0][0] == "Failed" and repo.finished[0][2] == "JobReviewRequired"


@pytest.mark.asyncio
async def test_manual_job_requires_witness(job, monkeypatch):
    service, repo, user = job
    async def forbidden(*args, **kwargs):
        pytest.fail("sessionless job reached runtime")
    monkeypatch.setattr(job_service, "execute_task_definition", forbidden)
    with pytest.raises(execution.AutomationTaskExecutionForbidden):
        await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
    assert repo.claim is None and repo.finished == []


@pytest.mark.asyncio
async def test_job_rechecks_same_session_and_excludes_parallel_admission(job, monkeypatch):
    service, repo, user = job
    contexts = []
    entered = asyncio.Event()
    release = asyncio.Event()
    steps = []
    payloads = []

    async def authorize(context, *, db_session):
        assert db_session is repo
        assert context.authenticated_user is user
        contexts.append(context)

    async def runtime(task, *, user, request_id, correlation_id):
        steps.append(task["id"])
        payloads.append(task)
        if len(steps) == 1:
            entered.set()
            await release.wait()
        return ChatExecutionResult(answer="done", status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id))

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    first = asyncio.create_task(service.execute_job("job-a", user, idempotency_key=uuid.uuid4()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        with pytest.raises(job_service.JobBusyError):
            await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
    finally:
        release.set()
        result = await first
    assert result["status"] == "Success" and result["independently_verified"] is False
    assert steps == ["job-a:step:0", "job-a:step:1"]
    assert [item["name"] for item in payloads] == ["First", "Second"]
    assert [item["primaryAgent"] for item in payloads] == ["assistant", "assistant"]
    assert repo.renewals == 2
    assert repo.events == [(0, "dispatch", None), (0, "observed", True),
                           (1, "dispatch", None), (1, "observed", True)]
    assert len(repo.finished) == 1
    assert contexts[0] is contexts[1] is contexts[-1]


@pytest.mark.asyncio
async def test_job_accepts_eligible_fallback_as_degraded_evidence(job, monkeypatch):
    service, repo, user = job

    async def authorize(context, *, db_session):
        return None

    async def runtime(task, *, user, request_id, correlation_id):
        return ChatExecutionResult(
            answer="Fallback briefing over the bound evidence.",
            status=ChatExecutionStatus.DEGRADED,
            metadata=ChatRuntimeMetadata(
                correlation_id=correlation_id, degraded_mode=True,
                degradation_reason="model_engine_fallback", fallback_level=1,
            ),
        )

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
    status, results, failure = repo.finished[0]
    assert status == "Success" and failure is None
    assert results[0]["success"] is True
    assert results[0]["degraded"] is True
    assert results[0]["degradation_reason"] == "model_engine_fallback"
    assert results[0]["response"] == "Fallback briefing over the bound evidence."


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["degraded", "revoked", "lost"])
async def test_job_stops_after_degradation_revocation_or_claim_loss(job, monkeypatch, failure):
    service, repo, user = job
    steps = []

    async def authorize(context, *, db_session):
        if failure == "revoked" and steps:
            raise PermissionError("revoked")

    async def runtime(task, *, user, request_id, correlation_id):
        steps.append(task["id"])
        if failure == "lost":
            repo.lose = True
        return ChatExecutionResult(
            answer="done", status=ChatExecutionStatus.DEGRADED if failure == "degraded" else ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id),
        )

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    expected = {"degraded": job_service.JobExecutionError,
                "revoked": execution.AutomationTaskExecutionForbidden,
                "lost": job_service.JobClaimLost}[failure]
    with pytest.raises(expected):
        await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
    assert steps == ["job-a:step:0"]
    if failure == "lost":
        assert repo.finished == []
    else:
        assert repo.finished[0][0] == "Failed"
        assert len(repo.finished[0][1]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_evidence", [False, True])
async def test_scheduled_job_uses_current_account_authority(job, monkeypatch, terminal_evidence):
    from contextlib import asynccontextmanager
    from ai_karen_engine.persistence.postgres import transactions

    service, repo, user = job
    seen = []
    recovery_checks = []
    key = execution.legacy_queue_occurrence_key(
        tenant_id=str(user.tenant_id), owner_id=str(user.user_id), item_id="queue-job",
    )

    async def fresh(*, user_id, tenant_id, db_session):
        assert db_session is repo
        assert (user_id, tenant_id) == (str(user.user_id), str(user.tenant_id))
        seen.append("account")
        return user

    async def runtime(task, *, user, request_id, correlation_id):
        seen.append(task["id"])
        return ChatExecutionResult(answer="done", status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id))

    monkeypatch.setattr(execution, "resolve_scheduled_principal", fresh)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    monkeypatch.setattr(job_service, "get_job_service", lambda: service)
    from ai_karen_engine.persistence.repositories.postgres_queue_client import PostgresQueueClient

    async def lock(session, *, item_id, claim_token, tenant_id):
        assert session is repo
        assert tenant_id == str(user.tenant_id)
        recovery_checks.append("source")
        return {"tenant_id": tenant_id, "created_by": str(user.user_id),
                "job_type": "Sequence", "target_id": "job-a"}

    @asynccontextmanager
    async def transaction(tenant_id, *, user_id):
        assert (tenant_id, user_id) == (str(user.tenant_id), str(user.user_id))
        recovery_checks.append("transaction")
        yield repo

    async def read_terminal(session, **kwargs):
        assert session is repo
        assert kwargs == {
            "tenant_id": str(user.tenant_id), "created_by": str(user.user_id),
            "occurrence_key": key, "target_type": "Job", "target_id": "job-a",
            "execution_id": repo.consumed[key],
        }
        assert len(repo.finished) == 1 and repo.finished[0][0] == "Success"
        recovery_checks.append("terminal")
        return repo.finished[0][0] if terminal_evidence else None

    monkeypatch.setattr(transactions, "async_transaction_scope", transaction)
    monkeypatch.setattr(execution, "get_automation_repository", lambda: repo)
    monkeypatch.setattr(repo, "read_scheduled_terminal_status", read_terminal, raising=False)

    monkeypatch.setattr(PostgresQueueClient, "lock_automation_dispatch_claim", staticmethod(lock))
    result = await execution.execute_automation_target(
        job_type="Sequence", target_id="job-a", user=user,
        source_id="queue-job", occurrence_key=key,
            source_claim=execution.ScheduledSourceClaim("queue", "queue-job", str(uuid.uuid4())),
    )
    assert result["status"] == "Success"
    assert seen == ["account", "account", "account", "job-a:step:0",
                    "account", "account", "job-a:step:1", "account"]
    recovery_checks.clear()
    replay = dict(
        job_type="Job", target_id="job-a", user=user,
        source_id="queue-job", occurrence_key=key,
        source_claim=execution.ScheduledSourceClaim("queue", "queue-job", str(uuid.uuid4())),
    )
    if terminal_evidence:
        recovered = await execution.execute_automation_target(**replay)
        assert recovered == {
            "target_type": "Job", "target_id": "job-a",
            "execution_id": repo.consumed[key], "status": "Success",
            "recovered_terminal": True, "independently_verified": False,
        }
    else:
        with pytest.raises(execution.TaskExecutionRequestConflict) as conflict:
            await execution.execute_automation_target(**replay)
        assert conflict.value.execution_id == repo.consumed[key]
    assert recovery_checks == ["source", "source", "transaction", "source", "terminal", "source"]
    assert seen.count("job-a:step:0") == seen.count("job-a:step:1") == 1
    assert len(repo.finished) == 1
    next_key = execution.legacy_queue_occurrence_key(
        tenant_id=str(user.tenant_id), owner_id=str(user.user_id), item_id="next-queue-job",
    )
    await execution.execute_automation_target(
        job_type="Sequence", target_id="job-a", user=user,
        source_id="next-queue-job", occurrence_key=next_key,
        source_claim=execution.ScheduledSourceClaim("queue", "next-queue-job", str(uuid.uuid4())),
    )
    assert seen.count("job-a:step:0") == 2
    assert len(repo.finished) == 2


@pytest.mark.asyncio
async def test_job_consumed_key_cannot_restart_completed_chain(job, monkeypatch):
    service, repo, user = job
    seen = []
    key = uuid.uuid4()
    async def authorize(context, *, db_session):
        assert context.authenticated_user is user
    async def runtime(task, *, user, request_id, correlation_id):
        seen.append(task["id"])
        return ChatExecutionResult(answer="done", status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id))
    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    await service.execute_job("job-a", user, idempotency_key=key)
    with pytest.raises(execution.TaskExecutionRequestConflict) as conflict:
        await service.execute_job("job-a", user, idempotency_key=key)
    assert conflict.value.execution_id == repo.consumed[key]
    assert len(seen) == 2 and len(repo.finished) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["runtime_exception", "journal_failure", "identity_mismatch", "cancelled"])
async def test_interrupted_step_never_fabricates_terminal_result(job, monkeypatch, failure):
    service, repo, user = job
    async def authorize(context, *, db_session):
        assert context.authenticated_user is user

    async def runtime(task, *, user, request_id, correlation_id):
        assert repo.events == [(0, "dispatch", None)]
        if failure == "runtime_exception":
            raise RuntimeError("connection lost")
        if failure == "cancelled":
            raise asyncio.CancelledError()
        return ChatExecutionResult(answer="done", status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=(
                "wrong" if failure == "identity_mismatch" else correlation_id
            )))

    repo.fail_observation = failure == "journal_failure"
    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    with pytest.raises(asyncio.CancelledError if failure == "cancelled" else job_service.JobClaimLost):
        await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
    assert repo.events == [(0, "dispatch", None)]
    assert repo.finished == [] and repo.claim is not None
    with pytest.raises(job_service.JobBusyError):
        await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())


@pytest.mark.asyncio
async def test_abandonment_requires_original_session_and_never_invokes_runtime(job, monkeypatch):
    service, repo, user = job
    decisions = []

    async def abandon(job_id, tenant_id, *, created_by, expected_revision, authorize_reconciliation):
        await authorize_reconciliation(repo)
        decisions.append((job_id, tenant_id, created_by, expected_revision))
        return {"id": job_id, "status": "Abandoned"}

    async def forbidden(*args, **kwargs):
        pytest.fail("reconciliation invoked execution")

    monkeypatch.setattr(repo, "abandon_interrupted_job", abandon, raising=False)
    monkeypatch.setattr(job_service, "execute_task_definition", forbidden)
    with pytest.raises(execution.AutomationTaskExecutionForbidden):
        await service.abandon_interrupted_job(
            "job-a", user=user, expected_revision="a" * 64, acknowledge_unknown_effects=False,
        )
    with pytest.raises(execution.AutomationTaskExecutionForbidden):
        await service.abandon_interrupted_job(
            "job-a", user=user, expected_revision="a" * 64, acknowledge_unknown_effects=True,
        )
    assert decisions == []

    async def authorize(context, *, db_session):
        assert context.authenticated_user is user and db_session is repo

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    result = await service.abandon_interrupted_job(
        "job-a", user=user, expected_revision="a" * 64, acknowledge_unknown_effects=True,
    )
    assert result["status"] == "Abandoned"
    assert decisions == [("job-a", str(user.tenant_id), str(user.user_id), "a" * 64)]
    assert repo.claim is None and not repo.events


@pytest.mark.asyncio
async def test_terminal_journal_failure_does_not_downgrade_completed_runtime(job, monkeypatch):
    service, repo, user = job
    attempts = []

    async def authorize(context, *, db_session):
        assert context.authenticated_user is user

    async def runtime(task, *, user, request_id, correlation_id):
        return ChatExecutionResult(answer="done", status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id))

    async def finish(*args, **kwargs):
        attempts.append(kwargs["status"])
        raise RuntimeError("terminal journal unavailable")

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize)
    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    monkeypatch.setattr(repo, "complete_job", finish)
    with pytest.raises(job_service.JobClaimLost, match="terminal evidence unavailable"):
        await service.execute_job("job-a", user, idempotency_key=uuid.uuid4())
    assert attempts == ["Success"]
    assert repo.events == [(0, "dispatch", None), (0, "observed", True),
                           (1, "dispatch", None), (1, "observed", True)]
    assert repo.claim is not None and repo.finished == []


@pytest.mark.asyncio
async def test_job_passes_earlier_step_output_into_the_next_step(job, monkeypatch):
    service, repo, user = job
    repo.steps = [
        {"task_id": "task-first"},
        {
            "task_id": "task-second",
            "inputs": [{
                "name": "evidence", "type": "string",
                "source": {"step": 0, "field": "answer"}, "required": True,
            }],
        },
    ]
    seen = []

    async def authorize(context, *, db_session):
        assert db_session is repo

    monkeypatch.setattr(
        ChatExecutionContext, "revalidate_runtime_task_execution_session", authorize,
    )

    async def runtime(task, *, user, request_id, correlation_id, **kwargs):
        seen.append((task["id"], kwargs.get("bound_inputs")))
        answer = "Kingston headline and citation" if len(seen) == 1 else "Briefing written from bound evidence"
        return ChatExecutionResult(
            answer=answer, status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id),
        )

    monkeypatch.setattr(job_service, "execute_task_definition", runtime)
    result = await service.execute_job("job-bind", user, idempotency_key=uuid.uuid4())

    assert result["status"] == "Success"
    assert seen[0][1] is None
    assert seen[1][1] == {"evidence": "Kingston headline and citation"}
    _status, results, _error = repo.finished[0]
    receipt = results[1]["input_bindings"][0]
    assert receipt["name"] == "evidence" and receipt["source_step"] == 0
    assert len(receipt["sha256"]) == 64
    assert repo.binding_evidence[1][0]["sha256"] == receipt["sha256"]


@pytest.mark.asyncio
async def test_create_job_validates_and_persists_step_bindings(job):
    service, repo, user = job
    created = await service.create_job({
        "name": "Bound sequence",
        "description": "Research then write",
        "tasks": [
            {"task_id": "task-first"},
            {
                "task_id": "task-second",
                "inputs": [{
                    "name": "evidence", "type": "string",
                    "source": {"step": 0, "field": "answer"}, "required": True,
                }],
            },
        ],
    }, user_context=user)
    assert created["tasks"][1]["inputs"][0]["name"] == "evidence"

    with pytest.raises(ValueError, match="earlier step"):
        await service.create_job({
            "name": "Bad sequence",
            "description": "Forward reference",
            "tasks": [
                {"task_id": "task-first", "inputs": [{
                    "name": "evidence", "type": "string",
                    "source": {"step": 1, "field": "answer"},
                }]},
                {"task_id": "task-second"},
            ],
        }, user_context=user)


@pytest.mark.asyncio
async def test_stale_manual_revision_rejected_before_claim(monkeypatch):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock, MagicMock
    from ai_karen_engine.persistence.repositories import automation_repository as repo

    original = {"name": "Original", "tasks": [{"task_id": "a"}]}
    current = {**original, "name": "Edited elsewhere"}
    result = MagicMock()
    result.mappings.return_value.one_or_none.return_value = current
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    @asynccontextmanager
    async def transaction(*args, **kwargs):
        yield session

    monkeypatch.setattr(repo, "async_transaction_scope", transaction)
    repository = repo.SqlAutomationRepository()
    monkeypatch.setattr(repository, "_reject_consumed_execution_request", AsyncMock())
    consume = AsyncMock()
    monkeypatch.setattr(repository, "_consume_execution_request", consume)
    with pytest.raises(repo.JobRevisionConflictError):
        await repository.mark_job_running(
            "job-a", "tenant-a", created_by="owner-a", claim_token=str(uuid.uuid4()),
            lease_seconds=60, authorize_claim=AsyncMock(), idempotency_key=uuid.uuid4(),
            expected_revision=repo.compute_job_revision(original),
        )
    session.execute.assert_awaited_once()
    assert "FOR UPDATE" in str(session.execute.await_args.args[0])
    consume.assert_not_awaited()
