-- KWA-01D3 P0-C: single durable long-polling lease per globally owned bot.
-- The global numeric bot identity already has one durable owner row; exactly
-- one process worldwide may long-poll getUpdates for it. The lease is keyed by
-- the same global provider bot id, carries no secrets, and expires unless a
-- live poller keeps advancing its safely processed offset. A conflicting live
-- lease is a graceful denial (never stolen, matching provider 409 semantics);
-- only an expired lease or the same tenant connection at a higher revision may
-- take over.
BEGIN;

CREATE TABLE public.channel_telegram_polling_leases (
    provider_bot_id bigint PRIMARY KEY CHECK (provider_bot_id > 0),
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE RESTRICT,
    connection_id text NOT NULL,
    connection_revision bigint NOT NULL CHECK (connection_revision > 0),
    poller_id text NOT NULL CHECK (length(poller_id) BETWEEN 8 AND 128),
    lease_expires_at timestamptz NOT NULL,
    last_offset bigint NOT NULL DEFAULT 0 CHECK (last_offset >= -1),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT channel_telegram_polling_lease_connection_fk
        FOREIGN KEY (tenant_id, connection_id)
        REFERENCES public.channel_connections (tenant_id, connection_id)
        ON DELETE CASCADE
);

CREATE INDEX channel_telegram_polling_lease_connection_idx
    ON public.channel_telegram_polling_leases (tenant_id, connection_id);

REVOKE ALL ON public.channel_telegram_polling_leases FROM PUBLIC;
DO $telegram_polling_lease_grants$
DECLARE client_role text;
BEGIN
    FOREACH client_role IN ARRAY ARRAY['anon','authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = client_role) THEN
            EXECUTE format(
                'REVOKE ALL ON public.channel_telegram_polling_leases FROM %I',
                client_role
            );
        END IF;
    END LOOP;
END
$telegram_polling_lease_grants$;

ALTER TABLE public.channel_telegram_polling_leases ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.channel_telegram_polling_leases FORCE ROW LEVEL SECURITY;
-- Lease existence must stay readable for global conflict detection (the
-- poller id is an opaque instance label, never a credential), while every
-- write can only ever carry the acting tenant as the lease holder.
CREATE POLICY channel_telegram_polling_lease_read_scope
ON public.channel_telegram_polling_leases FOR SELECT
USING (true);
CREATE POLICY channel_telegram_polling_lease_insert_scope
ON public.channel_telegram_polling_leases FOR INSERT
WITH CHECK (
    tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
);
CREATE POLICY channel_telegram_polling_lease_update_scope
ON public.channel_telegram_polling_leases FOR UPDATE
USING (true)
WITH CHECK (
    tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
);
CREATE POLICY channel_telegram_polling_lease_delete_scope
ON public.channel_telegram_polling_leases FOR DELETE
USING (
    tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
);

COMMENT ON TABLE public.channel_telegram_polling_leases IS
    'Durable single-poller lease per globally owned Telegram bot for local '
    'long-polling ingress. Expires without a live heartbeat; a live foreign '
    'lease is a graceful denial, never stolen. No tokens, secrets or URLs.';

COMMIT;
