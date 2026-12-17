-- KPROV-02D.3A: immutable original connection selection, not execution authority.
-- No invented historical selection, no key material, no second ledger.
BEGIN;

ALTER TABLE public.runtime_chat_runs
    ADD COLUMN model_connection_selection JSONB,
    ADD CONSTRAINT ck_runtime_chat_model_connection CHECK (
        model_connection_selection IS NULL OR (
            jsonb_typeof(model_connection_selection) = 'object'
            AND model_connection_selection ?& ARRAY['scope', 'provider', 'model', 'credential_id']
            AND model_connection_selection - ARRAY['scope', 'provider', 'model', 'credential_id'] = '{}'::jsonb
            AND jsonb_typeof(model_connection_selection->'scope') = 'string'
            AND jsonb_typeof(model_connection_selection->'provider') = 'string'
            AND jsonb_typeof(model_connection_selection->'model') = 'string'
            AND (model_connection_selection->>'provider') ~ '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,99}$'
            AND (model_connection_selection->>'model') ~ '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$'
            AND lower(model_connection_selection->>'provider') <> 'auto'
            AND lower(model_connection_selection->>'model') <> 'auto'
            AND submission_id IS NOT NULL
            AND (
                (
                    model_connection_selection->>'scope' = 'shared'
                    AND model_connection_selection->'credential_id' = 'null'::jsonb
                    AND (submission_id ~ '^draft-v1-[1-9][0-9]{0,15}$'
                         OR submission_id ~ '^draft-v2-[1-9][0-9]{0,15}-[a-f0-9]{64}$')
                )
                OR (
                    model_connection_selection->>'scope' = 'personal'
                    AND jsonb_typeof(model_connection_selection->'credential_id') = 'string'
                    AND (model_connection_selection->>'credential_id') ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                    AND (model_connection_selection->>'credential_id') <> '00000000-0000-0000-0000-000000000000'
                    AND submission_id ~ '^draft-v1-[1-9][0-9]{0,15}$'
                )
            )
        ) IS TRUE
    );

CREATE INDEX runtime_chat_runs_retry_model_idx
    ON public.runtime_chat_runs (tenant_id, user_id, conversation_id, retry_prepared_revision)
    WHERE retry_prepared_revision IS NOT NULL;

CREATE FUNCTION public.reject_runtime_chat_model_connection_change()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF NEW.model_connection_selection IS DISTINCT FROM OLD.model_connection_selection THEN
        RAISE EXCEPTION 'runtime_chat_model_connection_immutable' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER runtime_chat_model_connection_immutable
    BEFORE UPDATE OF model_connection_selection ON public.runtime_chat_runs
    FOR EACH ROW EXECUTE FUNCTION public.reject_runtime_chat_model_connection_change();

COMMENT ON COLUMN public.runtime_chat_runs.model_connection_selection IS
    'Immutable optional explicit connection locator for retry consistency; not execution authorization or key material. Historical and unbound rows remain NULL.';

COMMIT;
