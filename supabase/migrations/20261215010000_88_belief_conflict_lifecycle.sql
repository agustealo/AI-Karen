-- KPERSONAL-01H: Governed belief-conflict lifecycle for contradiction_event.
-- The contradiction table existed since the 03 baseline but carried no
-- ownership, no competing-assertion identity and no resolution state beyond a
-- bare status string. The projector's QUARANTINE branch never wrote to it, so
-- competing eligible evidence was preserved only as invisible ledger events.
--
-- This migration extends the EXISTING canonical table in place. It does not
-- create a parallel authority, and it deliberately does NOT enforce one
-- open conflict per projection slot: every distinct competing assertion set
-- remains attributable through its own idempotent conflict identity.
-- Deduplication applies to retries of the same evidence relationship only.
--
-- Deployment order: apply this forward-only migration before deploying
-- projector code that writes the new columns.

BEGIN;

ALTER TABLE public.contradiction_event
    ADD COLUMN IF NOT EXISTS tenant_id uuid,
    ADD COLUMN IF NOT EXISTS user_id uuid,
    ADD COLUMN IF NOT EXISTS category varchar(100),
    ADD COLUMN IF NOT EXISTS attribute varchar(255),
    ADD COLUMN IF NOT EXISTS conflict_key varchar(64),
    ADD COLUMN IF NOT EXISTS conflict_reason varchar(50),
    ADD COLUMN IF NOT EXISTS cardinality varchar(30),
    ADD COLUMN IF NOT EXISTS slot_qualifiers jsonb NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS competing_assertions jsonb NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS active_assertion_id uuid,
    ADD COLUMN IF NOT EXISTS active_event_id uuid,
    ADD COLUMN IF NOT EXISTS resolution_decision varchar(50),
    ADD COLUMN IF NOT EXISTS resolved_by varchar(255),
    ADD COLUMN IF NOT EXISTS resolution_source_event_id uuid,
    ADD COLUMN IF NOT EXISTS resolution_note text;

-- Legacy rows recorded a bare pairwise status. Normalize NULLs so the
-- reader's explicit open/resolved filter has deterministic semantics.
UPDATE public.contradiction_event
    SET resolution_status = 'open'
    WHERE resolution_status IS NULL;

-- Resolution lifecycle state is a closed vocabulary. Legacy values outside
-- it cannot exist: the baseline only ever wrote the default 'open'.
ALTER TABLE public.contradiction_event
    DROP CONSTRAINT IF EXISTS ck_contradiction_resolution_status;
ALTER TABLE public.contradiction_event
    ADD CONSTRAINT ck_contradiction_resolution_status
    CHECK (resolution_status IN ('open', 'deferred', 'resolved'));

ALTER TABLE public.contradiction_event
    DROP CONSTRAINT IF EXISTS ck_contradiction_resolution_decision;
ALTER TABLE public.contradiction_event
    ADD CONSTRAINT ck_contradiction_resolution_decision
    CHECK (
        resolution_decision IS NULL
        OR resolution_decision IN (
            'confirm_incoming', 'retain_existing', 'reject_incoming',
            'correct_to', 'defer', 'keep_selected_members',
            'superseded_by_correction', 'reconciled'
        )
    );

-- Idempotent conflict identity: the canonical scope, slot and the exact
-- competing assertion identity set, hashed. Distinct evidence relationships
-- always produce distinct keys, so no competing assertion is ever suppressed.
CREATE UNIQUE INDEX IF NOT EXISTS uq_contradiction_conflict_key
    ON public.contradiction_event (conflict_key)
    WHERE conflict_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_contradiction_open_scope
    ON public.contradiction_event (tenant_id, user_id, attribute, resolution_status)
    WHERE tenant_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_contradiction_incoming_event
    ON public.contradiction_event (event_id);

-- Assertion integrity for NEW rows without validating legacy provenance:
-- dangling historical IDs stay inspectable via NOT VALID enforcement.
ALTER TABLE public.contradiction_event
    DROP CONSTRAINT IF EXISTS fk_contradiction_source_assertion;
ALTER TABLE public.contradiction_event
    ADD CONSTRAINT fk_contradiction_source_assertion
    FOREIGN KEY (source_assertion_id)
    REFERENCES public.memory_assertion (assertion_id) ON DELETE CASCADE
    NOT VALID;

ALTER TABLE public.contradiction_event
    DROP CONSTRAINT IF EXISTS fk_contradiction_target_assertion;
ALTER TABLE public.contradiction_event
    ADD CONSTRAINT fk_contradiction_target_assertion
    FOREIGN KEY (target_assertion_id)
    REFERENCES public.memory_assertion (assertion_id) ON DELETE CASCADE
    NOT VALID;

-- Tenant isolation, following the profile_fact tenant-RLS convention.
-- Pre-lifecycle rows (tenant_id IS NULL) remain visible only to service
-- administration, not to tenant-scoped consumers.
ALTER TABLE public.contradiction_event ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.contradiction_event FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS contradiction_event_tenant_isolation ON public.contradiction_event;

CREATE POLICY contradiction_event_tenant_isolation ON public.contradiction_event
    FOR ALL
    USING (
        tenant_id = NULLIF(
            current_setting('app.current_tenant_id', true), ''
        )::uuid
    )
    WITH CHECK (
        tenant_id = NULLIF(
            current_setting('app.current_tenant_id', true), ''
        )::uuid
    );

COMMENT ON TABLE public.contradiction_event IS
    'Attributable unresolved belief conflicts between eligible asserted evidence. One row per idempotent competing-assertion identity; competing assertions are never discarded to enforce slot uniqueness. Tenant-isolated with immutable assertion provenance.';

COMMENT ON COLUMN public.contradiction_event.conflict_key IS
    'Hashed identity of tenant, user, category, attribute, slot qualifiers, cardinality and the exact competing assertion set. Unique; replay of the same evidence relationship is idempotent and never reopens a resolved conflict.';

COMMIT;
