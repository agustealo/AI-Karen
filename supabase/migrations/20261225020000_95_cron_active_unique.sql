-- Backstop for the service-level duplicate-schedule guard: an owner cannot
-- hold two enabled schedules with identical scope, target, action, expression
-- and timezone. Disabled copies and distinct schedule expressions stay allowed.
BEGIN;
CREATE UNIQUE INDEX uq_automation_cron_active_equivalent
    ON public.automation_cron_jobs (
        tenant_id, created_by, job_type, target_id, action, schedule, timezone_id
    )
    WHERE enabled;
COMMIT;
