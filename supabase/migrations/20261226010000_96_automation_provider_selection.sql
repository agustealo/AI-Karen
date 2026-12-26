-- KAS-EXT-02B: Durable PostgreSQL automation provider selection, atomic audit, and resource ownership.
BEGIN;

CREATE TABLE IF NOT EXISTS public.automation_provider_selections (
    tenant_id uuid PRIMARY KEY,
    task_provider_id varchar(80) NOT NULL DEFAULT 'karen-tasks'
        CHECK (task_provider_id ~ '^[a-z][a-z0-9_-]*$'),
    workflow_provider_id varchar(80) NOT NULL DEFAULT 'karen-jobs'
        CHECK (workflow_provider_id ~ '^[a-z][a-z0-9_-]*$'),
    scheduler_provider_id varchar(80) NOT NULL DEFAULT 'karen-scheduler'
        CHECK (scheduler_provider_id ~ '^[a-z][a-z0-9_-]*$'),
    editor_id varchar(80) NOT NULL DEFAULT 'karen-studio'
        CHECK (editor_id ~ '^[a-z][a-z0-9_-]*$'),
    revision integer NOT NULL DEFAULT 1 CHECK (revision >= 1),
    updated_by varchar(128) NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.automation_provider_selection_audit (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    actor_user_id varchar(128) NOT NULL CHECK (length(actor_user_id) > 0),
    previous_revision integer NOT NULL CHECK (previous_revision >= 0),
    new_revision integer NOT NULL CHECK (new_revision >= 1 AND new_revision = previous_revision + 1),
    previous_selection jsonb NOT NULL,
    new_selection jsonb NOT NULL,
    correlation_id varchar(128) NOT NULL DEFAULT '',
    recorded_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_automation_provider_selection_audit_tenant_time
    ON public.automation_provider_selection_audit (tenant_id, recorded_at DESC);

CREATE TABLE IF NOT EXISTS public.automation_resource_ownership (
    tenant_id uuid NOT NULL,
    resource_kind varchar(40) NOT NULL CHECK (resource_kind IN ('task', 'workflow', 'schedule')),
    resource_id varchar(128) NOT NULL CHECK (length(resource_id) > 0),
    provider_id varchar(80) NOT NULL CHECK (provider_id ~ '^[a-z][a-z0-9_-]*$'),
    installation_id varchar(128) NOT NULL CHECK (length(installation_id) > 0),
    connection_id varchar(128) NOT NULL CHECK (length(connection_id) > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, resource_kind, resource_id)
);

ALTER TABLE public.automation_provider_selections ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.automation_provider_selections FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS automation_provider_selections_tenant ON public.automation_provider_selections;
CREATE POLICY automation_provider_selections_tenant ON public.automation_provider_selections
    USING (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid);

ALTER TABLE public.automation_provider_selection_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.automation_provider_selection_audit FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS automation_provider_selection_audit_tenant ON public.automation_provider_selection_audit;
CREATE POLICY automation_provider_selection_audit_tenant ON public.automation_provider_selection_audit
    USING (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid);

ALTER TABLE public.automation_resource_ownership ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.automation_resource_ownership FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS automation_resource_ownership_tenant ON public.automation_resource_ownership;
CREATE POLICY automation_resource_ownership_tenant ON public.automation_resource_ownership
    USING (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.automation_provider_selections TO authenticated';
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.automation_provider_selection_audit TO authenticated';
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.automation_resource_ownership TO authenticated';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.automation_provider_selections TO service_role';
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.automation_provider_selection_audit TO service_role';
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.automation_resource_ownership TO service_role';
    END IF;
END $$;

COMMIT;
