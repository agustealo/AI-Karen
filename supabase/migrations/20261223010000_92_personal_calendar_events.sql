-- Personal calendar events are independent of executable automation tasks and
-- of personal planner commitments. Timed and all-day representations are
-- mutually exclusive; all-day end dates are exclusive and timezone-independent.
BEGIN;
CREATE TABLE public.personal_calendar_events (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    owner_id uuid NOT NULL REFERENCES public.auth_users(user_id) ON DELETE RESTRICT,
    title varchar(240) NOT NULL CHECK (length(btrim(title)) > 0),
    description text NOT NULL DEFAULT '',
    location varchar(512) NOT NULL DEFAULT '',
    status varchar(16) NOT NULL DEFAULT 'scheduled'
        CHECK (status IN ('scheduled', 'cancelled')),
    starts_at timestamptz,
    ends_at timestamptz,
    start_date date,
    end_date date,
    timezone varchar(128) NOT NULL,
    revision integer NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_calendar_event_temporal CHECK (
        (starts_at IS NOT NULL AND ends_at IS NOT NULL
            AND start_date IS NULL AND end_date IS NULL
            AND ends_at > starts_at)
        OR
        (starts_at IS NULL AND ends_at IS NULL
            AND start_date IS NOT NULL AND end_date IS NOT NULL
            AND end_date > start_date)
    ),
    CONSTRAINT uq_calendar_event_scope UNIQUE (id, tenant_id, owner_id)
);
CREATE INDEX idx_calendar_event_owner_timed
    ON public.personal_calendar_events (tenant_id, owner_id, starts_at)
    WHERE starts_at IS NOT NULL;
CREATE INDEX idx_calendar_event_owner_allday
    ON public.personal_calendar_events (tenant_id, owner_id, start_date)
    WHERE start_date IS NOT NULL;

CREATE TABLE public.personal_calendar_mutation_receipts (
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    owner_id uuid NOT NULL REFERENCES public.auth_users(user_id) ON DELETE RESTRICT,
    idempotency_key uuid NOT NULL,
    operation varchar(16) NOT NULL CHECK (operation IN ('create', 'update', 'cancel')),
    request_fingerprint varchar(64) NOT NULL
        CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
    event_id uuid NOT NULL,
    result_snapshot jsonb NOT NULL,
    revision integer NOT NULL CHECK (revision >= 1),
    correlation_id varchar(128) NOT NULL CHECK (length(correlation_id) > 0),
    persisted_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, owner_id, idempotency_key),
    CONSTRAINT fk_calendar_receipt_owner
        FOREIGN KEY (event_id, tenant_id, owner_id)
        REFERENCES public.personal_calendar_events (id, tenant_id, owner_id)
        ON DELETE CASCADE
);

ALTER TABLE public.personal_calendar_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.personal_calendar_events FORCE ROW LEVEL SECURITY;
CREATE POLICY personal_calendar_events_tenant ON public.personal_calendar_events
    USING (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid);

ALTER TABLE public.personal_calendar_mutation_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.personal_calendar_mutation_receipts FORCE ROW LEVEL SECURITY;
CREATE POLICY personal_calendar_receipts_tenant ON public.personal_calendar_mutation_receipts
    USING (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid);
COMMIT;
