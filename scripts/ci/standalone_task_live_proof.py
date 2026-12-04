"""Authenticated two-turn standalone save against the disposable first-boot stack.

Run only via the first-boot harness: this creates an actual saved definition.
No direct service calls, synthetic transcript, or model fixture.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import uuid
from urllib.parse import urlparse


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--cookie-file", required=True)
    parser.add_argument("--postgres-container", required=True)
    parser.add_argument("--db-user", required=True)
    parser.add_argument("--db-name", required=True)
    args = parser.parse_args()
    assert args.postgres_container.startswith("karen-beta-postgres-")
    assert args.db_name == "karen_beta_smoke"
    base = args.api_url.rstrip("/")
    target = urlparse(base)
    assert target.scheme == "http" and target.hostname in {"127.0.0.1", "localhost"}
    assert not target.username and not target.password and not target.path
    assert not target.query and not target.fragment and target.port is not None

    def http(path: str, payload=None, *, method="GET", expected=200):
        cmd = [
            "curl", "--silent", "--show-error", "--max-time", "90",
            "--cookie", args.cookie_file, "--request", method,
            "--write-out", "\n%{http_code}\n%header{x-karen-history-replay-reason}", base + path,
        ]
        if payload is not None:
            cmd += ["-H", "Content-Type: application/json", "--data", json.dumps(payload)]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        body, code, reason = result.stdout.rsplit("\n", 2)
        # Only the canonical fixed reason header, not response content.
        safe_reason = reason if re.fullmatch(r"[a-z_]{1,80}", reason) else "none"
        assert int(code) == expected, (
            f"{method} {path.split('/')[2]} returned HTTP {code}; replay_reason={safe_reason}"
        )
        return body

    def sql(statement: str):
        result = subprocess.run([
            "docker", "exec", args.postgres_container, "psql", "-At",
            "-v", "ON_ERROR_STOP=1", "-U", args.db_user, "-d", args.db_name,
            "-c", statement,
        ], capture_output=True, text=True, check=True)
        return result.stdout.strip()

    me = json.loads(http("/api/auth/me"))
    owner, tenant = str(uuid.UUID(me["user_id"])), str(uuid.UUID(me["tenant_id"]))
    scope = f"tenant_id='{tenant}'::uuid AND created_by='{owner}'::uuid"

    def counts():
        return tuple(int(sql(f"SELECT count(*) FROM public.{table} WHERE {scope}"))
                     for table in ("automation_tasks", "automation_cron_jobs",
                                   "automation_standalone_commitment_receipts"))

    def status(thread, run):
        return json.loads(http(f"/api/chat/ag-ui/runs/{thread}/{run}/status"))

    def send(thread, text, *, run_id=None):
        run, submission = run_id or uuid.uuid4().hex, uuid.uuid4().hex
        payload = {
            "threadId": thread, "runId": run,
            "messages": [{"id": submission, "role": "user", "content": text}],
            "tools": [], "context": [], "state": {}, "forwardedProps": {},
        }
        body = http("/api/chat/ag-ui", payload, method="POST")
        events = [json.loads(line[5:].strip()) for line in body.splitlines()
                  if line.startswith("data:") and line[5:].strip()]
        assert events and events[0]["type"] == "RUN_STARTED", "Missing AG-UI start"
        assert events[-1]["type"] == "RUN_FINISHED", "Run failed to finish"
        assert not any(e["type"] == "RUN_ERROR" for e in events), "AG-UI run error"
        assert status(thread, run)["status"] == "completed", "Run not durably completed"
        return payload, "".join(e.get("delta", "") for e in events
                                if e["type"] == "TEXT_MESSAGE_CONTENT"), events

    baseline = counts()
    session = str(uuid.uuid4())
    thread = str(uuid.UUID(json.loads(http(
        f"/api/conversations/ensure-session/{session}", method="POST",
    ))["id"]))
    purpose = "Inspect registered tools " + uuid.uuid4().hex[:12]
    criteria = "Report actual registered tools"
    proposal_submission, proposal, proposal_events = send(thread, f"Create a standalone task to {purpose} using agent researcher; acceptance criteria: {criteria}")
    assert "Save this definition?" in proposal
    assert "Nothing has been saved, scheduled or run." in proposal
    assert counts() == baseline, "Proposal created a task, cron or receipt"

    confirmation, saved, saved_events = send(thread, "Confirm")
    assert "Task saved:" in saved and "did not schedule or run" in saved
    matches = re.findall(r"\btask_[0-9a-f]{32}\b", saved)
    assert len(set(matches)) == 1, "Missing unique standalone task ID"
    task_id = matches[0]
    task = json.loads(http(f"/api/tasks/{task_id}"))
    assert task["name"] == purpose and task["primaryAgent"] == "researcher"
    assert task["acceptanceCriteria"] == criteria
    assert task["status"] == "Pending" and task["runCount"] == 0
    assert task["executionId"] is None
    assert counts() == (baseline[0] + 1, baseline[1], baseline[2] + 1)
    row = sql(f"SELECT task_id FROM public.automation_standalone_commitment_receipts WHERE {scope} AND task_id='{task_id}'")
    assert row == task_id, "Missing owner-scoped SQL receipt"
    assert sql(f"SELECT count(*) FROM public.automation_tasks WHERE {scope} AND task_id='{task_id}' AND run_count=0 AND runtime_task_id IS NULL") == "1"

    def one_event(events, name):
        found = [e["value"] for e in events if e.get("name") == name]
        assert len(found) == 1, f"Expected one {name} event"
        return found[0]

    proposal_name = "karen.standalone_task_proposal.v1"
    save_name = "karen.standalone_task_save_receipt.v1"
    public_proposal = one_event(proposal_events, proposal_name)
    assert set(public_proposal) == {"purpose", "primary_agent", "acceptance_criteria", "expires_at", "status", "persisted"}
    assert public_proposal["purpose"] == purpose and public_proposal["acceptance_criteria"] == criteria
    assert public_proposal["primary_agent"] == "researcher" and public_proposal["persisted"] is False
    public_receipt = one_event(saved_events, save_name)
    assert set(public_receipt) == {"task_id", "task_name", "agent", "persisted_at", "status", "replayed"}
    assert public_receipt["task_id"] == task_id and public_receipt["status"] == "saved"
    assert public_receipt["task_name"] == purpose and public_receipt["agent"] == "researcher"
    assert public_receipt["replayed"] is False
    restored = json.loads(http(f"/api/chat/ag-ui/threads/{thread}/history"))["replayEvents"]
    assert one_event(restored, proposal_name) == public_proposal
    assert one_event(restored, save_name) == public_receipt
    assert counts() == (baseline[0] + 1, baseline[1], baseline[2] + 1)

    def journal(submission, live_events):
        run = submission["runId"]
        observed = json.loads(http(f"/api/chat/ag-ui/runs/{thread}/{run}/events?after=0&limit=100"))
        assert observed["threadId"] == thread and observed["runId"] == run
        assert observed["owner_user_id"] == owner and observed["owner_tenant_id"] == tenant
        assert observed["runStatus"] == "completed" and observed["terminalConfirmed"] is True
        assert observed["journalTerminalObserved"] is True and observed["continuationAvailable"] is False
        assert observed["hasMore"] is False
        assert [entry["seq"] for entry in observed["events"]] == list(range(1, len(live_events) + 1))
        assert [entry["event"] for entry in observed["events"]] == live_events
        assert observed["nextCursor"] == len(live_events)

    journal(proposal_submission, proposal_events)
    journal(confirmation, saved_events)
    assert counts() == (baseline[0] + 1, baseline[1], baseline[2] + 1)

    # Same durable submission cannot execute twice, even with a new run ID.
    retry = {**confirmation, "runId": uuid.uuid4().hex}
    http("/api/chat/ag-ui", retry, method="POST", expected=409)
    assert counts() == (baseline[0] + 1, baseline[1], baseline[2] + 1)
    print("Standalone task live proof: authenticated AG-UI proposal and confirmation, "
          "durable completion, exact journal readback, owner SQL receipt, no cron or execution, duplicate refused.")

    # Fault injection belongs only to this disposable integration harness.
    # Force lease expiry INSIDE the actual save transaction after the task
    # INSERT and receipt INSERT have occurred. A nontransactional sequence
    # proves the scoped fault was reached even when both writes roll back.
    fault_thread = str(uuid.UUID(json.loads(http(
        f"/api/conversations/ensure-session/{uuid.uuid4()}", method="POST",
    ))["id"]))
    fault_purpose = "Inspect registered tools " + uuid.uuid4().hex[:12]
    _, fault_proposal, fault_events = send(
        fault_thread, f"Create a standalone task to {fault_purpose} using agent researcher; acceptance criteria: {criteria}",
    )
    assert "Save this definition?" in fault_proposal
    assert one_event(fault_events, proposal_name)["purpose"] == fault_purpose
    stable_counts = counts()
    assert stable_counts == (baseline[0] + 1, baseline[1], baseline[2] + 1)
    fault_run = uuid.uuid4().hex
    fixture = "standalone_fence_" + uuid.uuid4().hex
    # Only generated UUIDs and the fixed ASCII purpose prefix enter DDL.
    sql(f"""
        CREATE SEQUENCE public.{fixture};
        CREATE FUNCTION public.{fixture}() RETURNS trigger LANGUAGE plpgsql AS $proof$
        DECLARE affected integer;
        BEGIN
            IF NEW.name = '{fault_purpose}'
               AND NEW.created_by = '{owner}'::uuid AND NEW.tenant_id = '{tenant}'::uuid THEN
                IF NOT EXISTS (
                    SELECT 1 FROM public.automation_standalone_commitment_receipts
                    WHERE task_id = NEW.task_id AND created_by = NEW.created_by
                      AND tenant_id = NEW.tenant_id
                ) THEN
                    RAISE EXCEPTION 'standalone fault reached without original receipt';
                END IF;
                UPDATE public.runtime_chat_runs
                SET lease_expires_at = clock_timestamp() - interval '1 second'
                WHERE tenant_id = NEW.tenant_id AND user_id = NEW.created_by
                  AND conversation_id = '{fault_thread}'::uuid
                  AND transport_run_id = '{fault_run}' AND status = 'running'
                  AND cancel_requested_at IS NULL AND lease_expires_at > clock_timestamp();
                GET DIAGNOSTICS affected = ROW_COUNT;
                IF affected <> 1 THEN
                    RAISE EXCEPTION 'standalone fault requires exactly one live lease';
                END IF;
                PERFORM nextval('public.{fixture}'::regclass);
            END IF;
            RETURN NEW;
        END;
        $proof$;
        CREATE TRIGGER {fixture} AFTER INSERT ON public.automation_tasks
            FOR EACH ROW EXECUTE FUNCTION public.{fixture}();
    """)
    try:
        _, denied, denied_events = send(fault_thread, "Confirm", run_id=fault_run)
        assert "The task save could not be verified." in denied
        assert not any(event.get("name") == save_name for event in denied_events)
        assert sql(f"SELECT last_value::text || ':' || is_called::text FROM public.{fixture}") == "1:true", (
            "Fault never reached the transaction after both inserts"
        )
        assert counts() == stable_counts, "Expired-lease save left a task, receipt or cron"
        assert sql(f"SELECT count(*) FROM public.automation_tasks WHERE {scope} AND name='{fault_purpose}'") == "0"
        print("Standalone task late-denial SQL proof: fault reached, both inserts rolled back, "
              "no cron or live saved event.")
        denied_history = json.loads(http(f"/api/chat/ag-ui/threads/{fault_thread}/history"))
        assert denied_history["messages"][-1]["content"] == denied
        assert not any(event.get("name") == save_name for event in denied_history["replayEvents"])
    finally:
        sql(f"""
            DROP TRIGGER {fixture} ON public.automation_tasks;
            DROP FUNCTION public.{fixture}();
            DROP SEQUENCE public.{fixture};
        """)
    print("Standalone task adversarial proof: injected lease expiry after both inserts, "
          "actual final guard denial, no task/commitment/cron residue and no saved event.")


if __name__ == "__main__":
    main()
