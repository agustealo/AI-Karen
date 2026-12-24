-- Research investigations: durable, tenant/owner-scoped research library.
-- Identity and metadata live in one row; each evidence revision is an immutable
-- bounded snapshot so restore never depends on re-running a search or on cache.
BEGIN;
CREATE TABLE public.research_investigations (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    owner_id uuid NOT NULL REFERENCES public.auth_users(user_id) ON DELETE RESTRICT,
    title varchar(200) NOT NULL CHECK (length(btrim(title)) > 0),
    query text NOT NULL CHECK (length(btrim(query)) > 0 AND length(query) <= 4000),
    mode varchar(32) NOT NULL CHECK (length(btrim(mode)) > 0),
    current_revision integer NOT NULL DEFAULT 1 CHECK (current_revision >= 1),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_research_investigation_scope UNIQUE (id, tenant_id, owner_id)
);
CREATE INDEX idx_research_investigation_owner_updated
    ON public.research_investigations (tenant_id, owner_id, updated_at DESC);

CREATE TABLE public.research_investigation_revisions (
    id uuid NOT NULL UNIQUE,
    investigation_id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    revision integer NOT NULL CHECK (revision >= 1),
    query text NOT NULL CHECK (length(btrim(query)) > 0 AND length(query) <= 4000),
    mode varchar(32) NOT NULL CHECK (length(btrim(mode)) > 0),
    snapshot jsonb NOT NULL,
    snapshot_bytes integer NOT NULL CHECK (snapshot_bytes > 0 AND snapshot_bytes <= 262144),
    source_count integer NOT NULL CHECK (source_count >= 0 AND source_count <= 200),
    citation_count integer NOT NULL CHECK (citation_count >= 0 AND citation_count <= 200),
    degraded boolean NOT NULL DEFAULT false,
    provider varchar(128) NOT NULL DEFAULT '',
    model varchar(256) NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (investigation_id, revision),
    CONSTRAINT fk_research_revision_investigation
        FOREIGN KEY (investigation_id, tenant_id, owner_id)
        REFERENCES public.research_investigations (id, tenant_id, owner_id)
        ON DELETE CASCADE
);

ALTER TABLE public.research_investigations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.research_investigations FORCE ROW LEVEL SECURITY;
CREATE POLICY research_investigations_tenant ON public.research_investigations
    USING (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid);

ALTER TABLE public.research_investigation_revisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.research_investigation_revisions FORCE ROW LEVEL SECURITY;
CREATE POLICY research_investigation_revisions_tenant ON public.research_investigation_revisions
    USING (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid);
COMMIT;
