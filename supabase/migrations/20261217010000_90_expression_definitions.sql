-- KEXPR-01B: durable, inert custom Expression definitions.
-- System definitions are host-owned; only personal/workspace definitions are stored.
BEGIN;

CREATE TABLE public.expression_definitions (
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    scope text NOT NULL CHECK (scope IN ('workspace', 'personal')),
    user_id uuid REFERENCES public.auth_users(user_id) ON DELETE CASCADE,
    expression_id varchar(96) NOT NULL CHECK (
        expression_id ~ '^[a-z][a-z0-9_-]{0,95}$'
        AND expression_id NOT IN ('conversation', 'automatic')
    ),
    version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
    name varchar(100) NOT NULL CHECK (length(btrim(name)) > 0),
    purpose varchar(1000) NOT NULL CHECK (length(btrim(purpose)) > 0),
    required_capabilities jsonb NOT NULL CHECK (
        jsonb_typeof(required_capabilities) = 'array'
        AND jsonb_array_length(required_capabilities) <= 32
        AND octet_length(required_capabilities::text) <= 8192
    ),
    optional_capabilities jsonb NOT NULL CHECK (
        jsonb_typeof(optional_capabilities) = 'array'
        AND jsonb_array_length(optional_capabilities) <= 32
        AND octet_length(optional_capabilities::text) <= 8192
    ),
    enabled boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT expression_definition_owner CHECK (
        (scope = 'workspace' AND user_id IS NULL)
        OR (scope = 'personal' AND user_id IS NOT NULL)
    )
);
CREATE UNIQUE INDEX expression_definitions_workspace_identity
    ON public.expression_definitions (tenant_id, expression_id)
    WHERE scope = 'workspace';
CREATE UNIQUE INDEX expression_definitions_personal_identity
    ON public.expression_definitions (tenant_id, user_id, expression_id)
    WHERE scope = 'personal';

ALTER TABLE public.expression_definitions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.expression_definitions FORCE ROW LEVEL SECURITY;
CREATE POLICY expression_definition_scope ON public.expression_definitions
    FOR ALL
    USING (
        tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
        AND (scope = 'workspace' OR
             user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid)
        AND NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
        AND (scope = 'workspace' OR
             user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid)
        AND NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
    );

REVOKE ALL ON public.expression_definitions FROM PUBLIC;
DO $expression_client_revoke$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON public.expression_definitions FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON public.expression_definitions FROM authenticated;
    END IF;
END;
$expression_client_revoke$;

COMMENT ON TABLE public.expression_definitions IS
    'Tenant and personal declarative Expression metadata. No runtime grant, prompt or provider credential.';
COMMIT;
