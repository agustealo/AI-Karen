-- KCON-490D.3D3B2B: terminal abandonment is not failure, success or retry eligibility.
BEGIN;
ALTER TABLE public.automation_jobs
    DROP CONSTRAINT automation_jobs_status_check,
    ADD CONSTRAINT automation_jobs_status_check
        CHECK (status IN ('Pending', 'Running', 'Success', 'Failed', 'Abandoned')),
    ADD COLUMN abandoned_execution_id uuid,
    ADD CONSTRAINT automation_jobs_abandonment_identity_check
        CHECK ((status = 'Abandoned') = (abandoned_execution_id IS NOT NULL));
COMMENT ON COLUMN public.automation_jobs.abandoned_execution_id IS
    'Historical attempt identity for owner abandonment evidence; never a live claim or permission.';
COMMIT;
