-- Installation-wide retained artifact references, not request execution grants.
-- No expiry or release until owner retirement can be independently qualified.
CREATE TABLE public.model_installation_references (
    reference_id uuid PRIMARY KEY CHECK (reference_id <> '00000000-0000-0000-0000-000000000000'::uuid),
    runtime_owner_id uuid NOT NULL CHECK (runtime_owner_id <> '00000000-0000-0000-0000-000000000000'::uuid),
    model_id text NOT NULL CHECK (length(btrim(model_id)) > 0),
    install_path text NOT NULL CHECK (install_path LIKE '/%' AND length(install_path) > 1),
    installation_receipt jsonb NOT NULL CHECK (
        jsonb_typeof(installation_receipt) = 'object'
        AND (installation_receipt->>'install_path') IS NOT DISTINCT FROM install_path
        AND (NOT (installation_receipt ? 'model_id')
             OR (installation_receipt->>'model_id') IS NOT DISTINCT FROM model_id)
    ),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX idx_model_installation_references_model
    ON public.model_installation_references (model_id);
CREATE INDEX idx_model_installation_references_path
    ON public.model_installation_references (install_path);
ALTER TABLE public.model_installation_references ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.model_installation_references FROM PUBLIC;
DO $acl$
BEGIN
    IF to_regrole('anon') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.model_installation_references FROM anon';
    END IF;
    IF to_regrole('authenticated') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.model_installation_references FROM authenticated';
    END IF;
    IF to_regrole('service_role') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.model_installation_references FROM service_role';
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.model_installation_references TO service_role';
    END IF;
END
$acl$;
COMMENT ON TABLE public.model_installation_references IS
    'Nonexpiring, immutable reference reservations for validated local installations. Not execution authorization. No runtime producer or release until retirement is qualified.';
