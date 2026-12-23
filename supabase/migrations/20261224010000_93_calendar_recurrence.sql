-- CAL-04: durable RFC 5545 recurrence on the existing calendar authority.
-- Additive: series rule on the event row, per-occurrence exceptions, receipts.
BEGIN;
ALTER TABLE public.personal_calendar_events ADD COLUMN recurrence_rule text;
ALTER TABLE public.personal_calendar_events ADD CONSTRAINT ck_calendar_recurrence_rule_nonempty
    CHECK (recurrence_rule IS NULL OR length(btrim(recurrence_rule)) > 0);

CREATE TABLE public.personal_calendar_event_exceptions (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    owner_id uuid NOT NULL REFERENCES public.auth_users(user_id) ON DELETE RESTRICT,
    series_id uuid NOT NULL,
    occurrence_key varchar(64) NOT NULL CHECK (length(btrim(occurrence_key)) > 0),
    action varchar(16) NOT NULL CHECK (action IN ('cancelled', 'overridden')),
    override_snapshot jsonb,
    revision integer NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_calendar_exception_occurrence UNIQUE (series_id, occurrence_key),
    CONSTRAINT fk_calendar_exception_series
        FOREIGN KEY (series_id, tenant_id, owner_id)
        REFERENCES public.personal_calendar_events (id, tenant_id, owner_id)
        ON DELETE CASCADE
);
CREATE INDEX idx_calendar_exception_owner
    ON public.personal_calendar_event_exceptions (tenant_id, owner_id, series_id);

CREATE TABLE public.personal_calendar_exception_receipts (
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    owner_id uuid NOT NULL REFERENCES public.auth_users(user_id) ON DELETE RESTRICT,
    idempotency_key uuid NOT NULL,
    operation varchar(16) NOT NULL CHECK (operation IN ('cancel', 'override', 'split')),
    request_fingerprint varchar(64) NOT NULL CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
    series_id uuid NOT NULL,
    occurrence_key varchar(64) NOT NULL CHECK (length(btrim(occurrence_key)) > 0),
    result_snapshot jsonb NOT NULL,
    revision integer NOT NULL CHECK (revision >= 1),
    correlation_id varchar(128) NOT NULL CHECK (length(correlation_id) > 0),
    persisted_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, owner_id, idempotency_key),
    CONSTRAINT fk_calendar_exception_receipt_series
        FOREIGN KEY (series_id, tenant_id, owner_id)
        REFERENCES public.personal_calendar_events (id, tenant_id, owner_id)
        ON DELETE CASCADE
);

ALTER TABLE public.personal_calendar_event_exceptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.personal_calendar_event_exceptions FORCE ROW LEVEL SECURITY;
CREATE POLICY personal_calendar_exceptions_tenant ON public.personal_calendar_event_exceptions
    USING (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid);

ALTER TABLE public.personal_calendar_exception_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.personal_calendar_exception_receipts FORCE ROW LEVEL SECURITY;
CREATE POLICY personal_calendar_exception_receipts_tenant ON public.personal_calendar_exception_receipts
    USING (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid);
COMMIT;
