-- KTELEGRAM-LOCAL-01 P0-B1: bind each webhook mutation claim to the exact
-- Vault credential generation observed when the claim was reserved. The
-- empty default can never equal a resolved snapshot version, so any claim
-- written before this column exists can only ever complete as unverified
-- and must be re-registered.
BEGIN;

ALTER TABLE public.channel_telegram_webhook_claims
    ADD COLUMN IF NOT EXISTS credential_snapshot_version text NOT NULL DEFAULT '';

COMMIT;
