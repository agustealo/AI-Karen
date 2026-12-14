-- Durable installation-wide removal reservation. No filesystem side effects
-- or execution grants are implied by a prepared receipt.
CREATE TABLE public.model_removal_operations (
    operation_id uuid PRIMARY KEY CHECK (operation_id <> '00000000-0000-0000-0000-000000000000'::uuid),
    actor_id uuid NOT NULL CHECK (actor_id <> '00000000-0000-0000-0000-000000000000'::uuid),
    tenant_id uuid NOT NULL CHECK (tenant_id <> '00000000-0000-0000-0000-000000000000'::uuid),
    model_id text NOT NULL CHECK (length(btrim(model_id)) > 0),
    install_path text NOT NULL CHECK (length(btrim(install_path)) > 0),
    delete_files boolean NOT NULL,
    prior_registry_entry jsonb NOT NULL CHECK (
        jsonb_typeof(prior_registry_entry) = 'object'
        AND (prior_registry_entry->>'install_path') IS NOT DISTINCT FROM install_path
        AND (NOT (prior_registry_entry ? 'model_id')
             OR (prior_registry_entry->>'model_id') IS NOT DISTINCT FROM model_id)
    ),
    state text NOT NULL DEFAULT 'prepared' CHECK (state = 'prepared'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE UNIQUE INDEX idx_model_removal_operations_model
    ON public.model_removal_operations (model_id);
CREATE UNIQUE INDEX idx_model_removal_operations_path
    ON public.model_removal_operations (install_path);

ALTER TABLE public.model_removal_operations ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.model_removal_operations FROM PUBLIC;

-- Match the existing portable server-owned lifecycle ACL. Do not expose
-- removal receipts through the Supabase client API, including default grants.
DO $acl$
BEGIN
    IF to_regrole('anon') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.model_removal_operations FROM anon';
    END IF;
    IF to_regrole('authenticated') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.model_removal_operations FROM authenticated';
    END IF;
    IF to_regrole('service_role') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.model_removal_operations FROM service_role';
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.model_removal_operations TO service_role';
    END IF;
END
$acl$;

COMMENT ON TABLE public.model_removal_operations IS
    'Immutable prepared removal intents. Every row blocks overlapping governed lifecycle mutations until a separately qualified recovery transition exists. Not a grant to remove artifacts.';
