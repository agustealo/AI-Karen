-- KCON-490D.3D2: preserve the existing multi-step job authority.
-- No backfill of unknown execution ownership. Legacy Running rows remain
-- unreconciled; an expired chain must not restart from step zero by default.
BEGIN;

ALTER TABLE public.automation_jobs
    ADD COLUMN claim_token uuid,
    ADD COLUMN claim_expires_at timestamptz,
    ADD CONSTRAINT automation_jobs_claim_pair CHECK (
        (claim_token IS NULL AND claim_expires_at IS NULL)
        OR (status = 'Running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL)
    );

CREATE INDEX idx_automation_jobs_claim_expiry
    ON public.automation_jobs (tenant_id, claim_expires_at)
    WHERE status = 'Running' AND claim_token IS NOT NULL;

COMMENT ON COLUMN public.automation_jobs.claim_token IS
    'Current job execution fence; never a user authorization grant.';
COMMENT ON COLUMN public.automation_jobs.claim_expires_at IS
    'Database lease deadline; expired chains require explicit reconciliation, not blind restart.';

COMMIT;
