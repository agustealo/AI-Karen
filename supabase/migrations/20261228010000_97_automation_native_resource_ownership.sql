-- KAS-EXT-02B: Native resource ownership is written in the same transaction
-- as the canonical task, job or schedule insert (including chat and recovery).
-- 96 may already be applied to local stacks; retain its migration identity.
BEGIN;

-- A migration role must be able to inspect ALL existing native rows. An RLS
-- filtered backfill is not acceptable. PostgreSQL errors if this would filter.
SET LOCAL row_security = off;
LOCK TABLE public.automation_tasks, public.automation_jobs,
    public.automation_cron_jobs, public.automation_resource_ownership
    IN SHARE ROW EXCLUSIVE MODE;

-- Only the canonical native tables prove the original provider. Never use
-- the tenant's mutable provider selection for existing resources.
WITH native_resources AS (
    SELECT tenant_id, 'task' AS resource_kind, task_id AS resource_id,
           'karen-tasks' AS provider_id FROM public.automation_tasks
    UNION ALL
    SELECT tenant_id, 'workflow', job_id, 'karen-jobs' FROM public.automation_jobs
    UNION ALL
    SELECT tenant_id, 'schedule', cron_id, 'karen-scheduler' FROM public.automation_cron_jobs
)
INSERT INTO public.automation_resource_ownership (
    tenant_id, resource_kind, resource_id, provider_id, installation_id, connection_id
)
SELECT tenant_id, resource_kind, resource_id, provider_id,
       'builtin:' || provider_id,
       'builtin:builtin:' || provider_id || ':' || tenant_id::text || ':' || provider_id
FROM native_resources
ON CONFLICT (tenant_id, resource_kind, resource_id) DO NOTHING;

-- Existing contradictory claims require operator reconciliation, not reassignment.
DO $$
BEGIN
    IF EXISTS (
        WITH native_resources AS (
            SELECT tenant_id, 'task' AS resource_kind, task_id AS resource_id,
                   'karen-tasks' AS provider_id FROM public.automation_tasks
            UNION ALL
            SELECT tenant_id, 'workflow', job_id, 'karen-jobs' FROM public.automation_jobs
            UNION ALL
            SELECT tenant_id, 'schedule', cron_id, 'karen-scheduler' FROM public.automation_cron_jobs
        )
        SELECT 1 FROM native_resources n
        LEFT JOIN public.automation_resource_ownership o
          USING (tenant_id, resource_kind, resource_id)
        WHERE o.provider_id IS DISTINCT FROM n.provider_id
           OR o.installation_id IS DISTINCT FROM 'builtin:' || n.provider_id
           OR o.connection_id IS DISTINCT FROM
                'builtin:builtin:' || n.provider_id || ':' || n.tenant_id::text || ':' || n.provider_id
    ) THEN
        RAISE EXCEPTION 'native automation ownership backfill conflicts with an existing binding';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION public.automation_pin_native_resource()
RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    resource_kind_value text;
    resource_id_value text;
    provider_value text;
    installation_value text;
    connection_value text;
BEGIN
    -- Provider and resource kind are derived from the native table, not a
    -- client payload or the current workspace provider selection.
    CASE TG_RELID
        WHEN 'public.automation_tasks'::regclass THEN
            resource_kind_value := 'task';
            resource_id_value := NEW.task_id;
            provider_value := 'karen-tasks';
        WHEN 'public.automation_jobs'::regclass THEN
            resource_kind_value := 'workflow';
            resource_id_value := NEW.job_id;
            provider_value := 'karen-jobs';
        WHEN 'public.automation_cron_jobs'::regclass THEN
            resource_kind_value := 'schedule';
            resource_id_value := NEW.cron_id;
            provider_value := 'karen-scheduler';
        ELSE
            RAISE EXCEPTION 'unsupported native automation resource table';
    END CASE;

    installation_value := 'builtin:' || provider_value;
    connection_value := 'builtin:' || installation_value || ':' ||
        NEW.tenant_id::text || ':' || provider_value;

    INSERT INTO public.automation_resource_ownership (
        tenant_id, resource_kind, resource_id, provider_id, installation_id, connection_id
    ) VALUES (
        NEW.tenant_id, resource_kind_value, resource_id_value,
        provider_value, installation_value, connection_value
    )
    ON CONFLICT (tenant_id, resource_kind, resource_id) DO NOTHING;

    IF NOT EXISTS (
        SELECT 1 FROM public.automation_resource_ownership o
        WHERE o.tenant_id = NEW.tenant_id
          AND o.resource_kind = resource_kind_value
          AND o.resource_id = resource_id_value
          AND o.provider_id = provider_value
          AND o.installation_id = installation_value
          AND o.connection_id = connection_value
    ) THEN
        RAISE EXCEPTION 'native automation resource ownership conflict'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS automation_pin_native_task ON public.automation_tasks;
CREATE TRIGGER automation_pin_native_task
    AFTER INSERT ON public.automation_tasks
    FOR EACH ROW EXECUTE FUNCTION public.automation_pin_native_resource();

DROP TRIGGER IF EXISTS automation_pin_native_workflow ON public.automation_jobs;
CREATE TRIGGER automation_pin_native_workflow
    AFTER INSERT ON public.automation_jobs
    FOR EACH ROW EXECUTE FUNCTION public.automation_pin_native_resource();

DROP TRIGGER IF EXISTS automation_pin_native_schedule ON public.automation_cron_jobs;
CREATE TRIGGER automation_pin_native_schedule
    AFTER INSERT ON public.automation_cron_jobs
    FOR EACH ROW EXECUTE FUNCTION public.automation_pin_native_resource();

COMMIT;
