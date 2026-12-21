-- One-time operator-reviewed recovery of pre-reference PostgreSQL job definitions.
-- No automatic conversion: the selected saved task cannot be inferred from a name.
BEGIN;
ALTER TABLE public.automation_jobs
    ADD COLUMN legacy_reference_recovery jsonb;
ALTER TABLE public.automation_jobs ADD CONSTRAINT automation_job_reference_recovery_shape
    CHECK (legacy_reference_recovery IS NULL OR COALESCE(
        jsonb_typeof(legacy_reference_recovery) = 'object'
        AND legacy_reference_recovery->>'version' = '1'
        AND jsonb_typeof(legacy_reference_recovery->'source_steps') = 'array'
        AND jsonb_typeof(legacy_reference_recovery->'replacement_steps') = 'array'
        AND jsonb_typeof(legacy_reference_recovery->'mapping') = 'object'
        AND legacy_reference_recovery->>'plan_revision' ~ '^[0-9a-f]{64}$',
        false));
COMMENT ON COLUMN public.automation_jobs.legacy_reference_recovery IS
    'Original inline steps and explicit recovery decision; archival only, never executed.';
COMMIT;
