-- KCON-490D.3D3: extend the existing consumed-request authority to jobs.
-- Preserve all previously consumed task keys, their PK, FKs, grants and RLS.
BEGIN;
ALTER TABLE public.automation_task_execution_requests
    RENAME TO automation_execution_requests;
ALTER TABLE public.automation_execution_requests RENAME COLUMN task_id TO target_id;
ALTER TABLE public.automation_execution_requests ADD COLUMN target_type text NOT NULL DEFAULT 'Task';
ALTER TABLE public.automation_execution_requests
    ADD CONSTRAINT automation_execution_requests_target_type CHECK (target_type IN ('Task', 'Job'));
ALTER TABLE public.automation_execution_requests ALTER COLUMN target_type DROP DEFAULT;
COMMENT ON TABLE public.automation_execution_requests IS
    'Immutable owner-scoped consumed task/job request identities. Admission only; not authorization or completion evidence.';
COMMIT;
