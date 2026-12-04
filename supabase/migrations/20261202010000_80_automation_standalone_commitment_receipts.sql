-- KCON-490: consumed standalone task identities survive task deletion.
-- Same automation authority; no task content, schedule, or execution grant.
BEGIN;

CREATE TABLE public.automation_standalone_commitment_receipts (
    task_id text PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    created_by uuid NOT NULL REFERENCES public.auth_users(user_id) ON DELETE CASCADE,
    definition_digest text NOT NULL CHECK (definition_digest ~ '^[0-9a-f]{64}$'),
    persisted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (task_id ~ '^task_[0-9a-f]{32}$')
);

-- Do not reference automation_tasks: deleting a task must not erase the
-- consumed commitment. Account and tenant erasure still cascade.
CREATE INDEX automation_standalone_receipts_owner
    ON public.automation_standalone_commitment_receipts (tenant_id, created_by);
CREATE INDEX automation_standalone_receipts_user
    ON public.automation_standalone_commitment_receipts (created_by);

ALTER TABLE public.automation_standalone_commitment_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.automation_standalone_commitment_receipts FORCE ROW LEVEL SECURITY;

CREATE POLICY automation_standalone_receipt_owner_read
    ON public.automation_standalone_commitment_receipts FOR SELECT
    USING (
        tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
        AND created_by = NULLIF(current_setting('app.current_user_id', true), '')::uuid
    );
CREATE POLICY automation_standalone_receipt_owner_insert
    ON public.automation_standalone_commitment_receipts FOR INSERT
    WITH CHECK (
        tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
        AND created_by = NULLIF(current_setting('app.current_user_id', true), '')::uuid
    );

REVOKE ALL ON public.automation_standalone_commitment_receipts FROM PUBLIC;
DO $revoke_clients$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON public.automation_standalone_commitment_receipts FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON public.automation_standalone_commitment_receipts FROM authenticated;
    END IF;
END;
$revoke_clients$;

COMMENT ON TABLE public.automation_standalone_commitment_receipts IS
    'Consumed standalone task commitments; inserted atomically with the task by the automation repository. No task payload or execution authorization.';

COMMIT;
