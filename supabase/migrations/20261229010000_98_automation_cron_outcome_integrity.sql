-- Separate scheduled occurrence evaluation, actual target execution, and
-- successful deliverable confirmation on automation_cron_jobs, and persist a
-- structured sanitized outcome record instead of relying on raw exception text.
BEGIN;

ALTER TABLE public.automation_cron_jobs
    ADD COLUMN IF NOT EXISTS last_scheduled_occurrence_at timestamptz,
    ADD COLUMN IF NOT EXISTS last_successful_delivery_at timestamptz,
    ADD COLUMN IF NOT EXISTS last_outcome jsonb;

COMMENT ON COLUMN public.automation_cron_jobs.last_scheduled_occurrence_at IS
    'UTC timestamp when the scheduler last processed a scheduled occurrence (executed, blocked awaiting review, enqueued, or failed to dispatch).';

COMMENT ON COLUMN public.automation_cron_jobs.last_run_at IS
    'UTC timestamp of the most recent actual execution of the scheduled Task or Job. Never updated when an occurrence is skipped or blocked awaiting review.';

COMMENT ON COLUMN public.automation_cron_jobs.last_successful_delivery_at IS
    'UTC timestamp when the scheduled deliverable most recently reached accepted/successful delivery.';

COMMENT ON COLUMN public.automation_cron_jobs.last_outcome IS
    'Sanitized structured consumer outcome (status, reason_code, summary, correlation_id, target_status, recorded_at). Must never store raw internal exceptions.';

COMMIT;
