-- KCON-490D.3C: consumed task execution requests, not result or policy authority.
BEGIN;

CREATE TABLE public.automation_task_execution_requests (
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    created_by uuid NOT NULL REFERENCES public.auth_users(user_id) ON DELETE CASCADE,
    idempotency_key uuid NOT NULL,
    task_id text NOT NULL,
    execution_id uuid NOT NULL,
    accepted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, created_by, idempotency_key),
    CHECK (length(task_id) > 0)
);

-- No task FK: deletion must not reopen a previously accepted request.
CREATE INDEX automation_task_execution_requests_user
    ON public.automation_task_execution_requests (created_by);
ALTER TABLE public.automation_task_execution_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.automation_task_execution_requests FORCE ROW LEVEL SECURITY;
CREATE POLICY automation_task_execution_request_owner_read
    ON public.automation_task_execution_requests FOR SELECT
    USING (
        tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
        AND created_by = NULLIF(current_setting('app.current_user_id', true), '')::uuid
    );
CREATE POLICY automation_task_execution_request_owner_insert
    ON public.automation_task_execution_requests FOR INSERT
    WITH CHECK (
        tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
        AND created_by = NULLIF(current_setting('app.current_user_id', true), '')::uuid
    );
REVOKE ALL ON public.automation_task_execution_requests FROM PUBLIC;
DO $revoke_clients$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON public.automation_task_execution_requests FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON public.automation_task_execution_requests FROM authenticated;
    END IF;
END;
$revoke_clients$;

COMMENT ON TABLE public.automation_task_execution_requests IS
    'Consumed owner-scoped manual and scheduled execution requests, inserted with the accepted task claim and start evidence. Never an execution grant or result.';

COMMIT;
