-- KSR-ORGANIZATION: user-owned conversation collections and explicit membership.
-- Suggested topic groups and related-conversation links stay non-authoritative
-- read-only projections; only explicit user actions persist rows here.
BEGIN;

CREATE TABLE IF NOT EXISTS public.conversation_collections (
    collection_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    name TEXT NOT NULL CONSTRAINT conversation_collections_name_check CHECK (
        char_length(btrim(name)) BETWEEN 1 AND 80
    ),
    normalized_name TEXT NOT NULL CHECK (normalized_name = lower(btrim(name))),
    description TEXT NULL CONSTRAINT conversation_collections_description_check CHECK (
        description IS NULL OR char_length(description) <= 240
    ),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (collection_id, tenant_id, user_id),
    UNIQUE (tenant_id, user_id, normalized_name)
);

ALTER TABLE public.conversation_collections
    DROP CONSTRAINT IF EXISTS conversation_collections_name_check,
    DROP CONSTRAINT IF EXISTS conversation_collections_description_check,
    ADD CONSTRAINT conversation_collections_name_check CHECK (char_length(btrim(name)) BETWEEN 1 AND 80),
    ADD CONSTRAINT conversation_collections_description_check CHECK (description IS NULL OR char_length(description) <= 240);

CREATE INDEX IF NOT EXISTS idx_conversation_collections_owner
    ON public.conversation_collections (tenant_id, user_id, updated_at DESC, collection_id DESC);

CREATE TABLE IF NOT EXISTS public.conversation_collection_members (
    collection_id UUID NOT NULL,
    conversation_id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    added_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (collection_id, conversation_id),
    FOREIGN KEY (collection_id, tenant_id, user_id)
        REFERENCES public.conversation_collections(collection_id, tenant_id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (conversation_id, tenant_id, user_id)
        REFERENCES public.conversations(conversation_id, tenant_id, user_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_conversation_collection_members_owner_conv
    ON public.conversation_collection_members (tenant_id, user_id, conversation_id);

CREATE INDEX IF NOT EXISTS idx_conversation_collection_members_collection
    ON public.conversation_collection_members (collection_id, added_at DESC, conversation_id DESC);

ALTER TABLE public.conversation_collections ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.conversation_collections FORCE ROW LEVEL SECURITY;

ALTER TABLE public.conversation_collection_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.conversation_collection_members FORCE ROW LEVEL SECURITY;

DO $policies$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'conversation_collections'
          AND policyname = 'conversation_collections_owner'
    ) THEN
        CREATE POLICY conversation_collections_owner
            ON public.conversation_collections FOR ALL
            USING (
                tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
            )
            WITH CHECK (
                tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
            );
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'conversation_collection_members'
          AND policyname = 'conversation_collection_members_owner'
    ) THEN
        CREATE POLICY conversation_collection_members_owner
            ON public.conversation_collection_members FOR ALL
            USING (
                tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
                AND EXISTS (
                    SELECT 1 FROM public.conversations AS c
                    WHERE c.conversation_id = conversation_collection_members.conversation_id
                      AND c.tenant_id = conversation_collection_members.tenant_id
                      AND c.user_id = conversation_collection_members.user_id
                      AND COALESCE(c.conversation_metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb
                )
            )
            WITH CHECK (
                tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
                AND EXISTS (
                    SELECT 1 FROM public.conversations AS c
                    WHERE c.conversation_id = conversation_collection_members.conversation_id
                      AND c.tenant_id = conversation_collection_members.tenant_id
                      AND c.user_id = conversation_collection_members.user_id
                      AND COALESCE(c.conversation_metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb
                )
            );
    END IF;
END;
$policies$;

REVOKE ALL ON public.conversation_collections, public.conversation_collection_members FROM PUBLIC;

DO $revoke$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON public.conversation_collections, public.conversation_collection_members FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON public.conversation_collections, public.conversation_collection_members FROM authenticated;
    END IF;
END;
$revoke$;

COMMENT ON TABLE public.conversation_collections IS
    'KSR-ORGANIZATION: user-owned named conversation collections; separated from read-only suggested groupings.';
COMMENT ON TABLE public.conversation_collection_members IS
    'KSR-ORGANIZATION: explicit many-to-many membership between user collections and non-private owned conversations.';

COMMIT;
