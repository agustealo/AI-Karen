#!/usr/bin/env bash
set -euo pipefail

# Read-only verification against the same database used for canonical migrations.
# Does not inspect or print private drafts or credentials.
: "${DATABASE_URL:?DATABASE_URL is required}"
if ! command -v psql >/dev/null 2>&1; then
  echo "error: psql is required to prove composer draft schema readiness" >&2
  exit 2
fi

# A schema read is a deployment preflight, not a substitute for authenticated
# conversation ownership and CAS read/write acceptance tests.
PGCONNECT_TIMEOUT="${PGCONNECT_TIMEOUT:-10}" psql "${DATABASE_URL}" \
  -X --set=ON_ERROR_STOP=1 --quiet --tuples-only --no-align <<'SQL'
DO $$
DECLARE
    drafts regclass := to_regclass('public.conversation_composer_drafts');
    runs regclass := to_regclass('public.runtime_chat_runs');
    policy_count integer;
    fk_count integer;
    policy_qual text;
    policy_check text;
    revision_ok boolean;
    rls_enabled boolean;
    rls_forced boolean;
BEGIN
    IF drafts IS NULL THEN
        RAISE EXCEPTION 'composer_draft_schema_missing: apply canonical migration 47';
    END IF;
    SELECT c.relrowsecurity, c.relforcerowsecurity
      INTO rls_enabled, rls_forced
      FROM pg_class c WHERE c.oid = drafts;
    IF NOT rls_enabled OR NOT rls_forced THEN
        RAISE EXCEPTION 'composer_draft_security_missing: RLS and FORCE RLS are required';
    END IF;
    SELECT count(*), max(qual), max(with_check)
      INTO policy_count, policy_qual, policy_check
      FROM pg_policies
     WHERE schemaname = 'public' AND tablename = 'conversation_composer_drafts';
    IF policy_count <> 1 THEN
        RAISE EXCEPTION 'composer_draft_policy_count_invalid';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'conversation_composer_drafts'
          AND policyname = 'conversation_composer_draft_owner'
          AND cmd = 'ALL' AND permissive = 'PERMISSIVE'
    ) THEN
        RAISE EXCEPTION 'composer_draft_owner_policy_missing';
    END IF;
    IF policy_qual IS NULL OR policy_check IS NULL
       OR policy_qual NOT LIKE '%app.current_tenant_id%'
       OR policy_qual NOT LIKE '%app.current_user_id%'
       OR policy_qual NOT LIKE '%conversations%'
       OR policy_check NOT LIKE '%app.current_tenant_id%'
       OR policy_check NOT LIKE '%app.current_user_id%'
       OR policy_check NOT LIKE '%conversations%' THEN
        RAISE EXCEPTION 'composer_draft_owner_predicates_invalid';
    END IF;
    SELECT count(*) INTO fk_count
      FROM pg_constraint fk
     WHERE fk.conrelid = drafts AND fk.contype = 'f' AND fk.convalidated
       AND (
         (fk.conkey = ARRAY[(SELECT attnum FROM pg_attribute WHERE attrelid = drafts AND attname = 'conversation_id')]::smallint[]
          AND fk.confrelid = 'public.conversations'::regclass
          AND fk.confkey = ARRAY[(SELECT attnum FROM pg_attribute WHERE attrelid = 'public.conversations'::regclass AND attname = 'conversation_id')]::smallint[]
          AND fk.confdeltype = 'c')
         OR
         (fk.conkey = ARRAY[(SELECT attnum FROM pg_attribute WHERE attrelid = drafts AND attname = 'tenant_id')]::smallint[]
          AND fk.confrelid = 'public.tenants'::regclass
          AND fk.confkey = ARRAY[(SELECT attnum FROM pg_attribute WHERE attrelid = 'public.tenants'::regclass AND attname = 'id')]::smallint[]
          AND fk.confdeltype = 'c')
         OR
         (fk.conkey = ARRAY[(SELECT attnum FROM pg_attribute WHERE attrelid = drafts AND attname = 'user_id')]::smallint[]
          AND fk.confrelid = 'public.auth_users'::regclass
          AND fk.confkey = ARRAY[(SELECT attnum FROM pg_attribute WHERE attrelid = 'public.auth_users'::regclass AND attname = 'user_id')]::smallint[]
          AND fk.confdeltype = 'c')
       );
    IF fk_count <> 3 THEN
        RAISE EXCEPTION 'composer_draft_foreign_keys_missing';
    END IF;
    SELECT EXISTS (
      SELECT 1 FROM pg_attribute
      WHERE attrelid = drafts AND attname = 'revision'
        AND atttypid = 'bigint'::regtype AND attnotnull
    ) INTO revision_ok;
    IF NOT revision_ok THEN
        RAISE EXCEPTION 'composer_draft_revision_contract_missing';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = drafts AND attname = 'attachment_references'
          AND atttypid = 'jsonb'::regtype AND attnotnull AND NOT attisdropped
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = drafts AND conname = 'ck_composer_attachment_references_array'
          AND contype = 'c' AND convalidated
    ) THEN
        RAISE EXCEPTION 'composer_draft_attachment_contract_missing: apply canonical migration 73';
    END IF;
    -- Run against the API's actual runtime database role. Schema/RLS
    -- existence alone cannot prove that this role can read and CAS drafts.
    -- Do not assume that a migrator/superuser connection is the API role.
    IF NOT has_schema_privilege(current_user, 'public', 'USAGE')
       OR NOT has_table_privilege(current_user, drafts, 'SELECT')
       OR NOT has_table_privilege(current_user, drafts, 'INSERT')
       OR NOT has_table_privilege(current_user, drafts, 'UPDATE') THEN
        RAISE EXCEPTION 'composer_draft_runtime_grant_missing';
    END IF;
    -- Causal retry evidence belongs to the existing scoped run ledger.
    IF runs IS NULL OR NOT EXISTS (
        SELECT 1 FROM pg_class WHERE oid = runs AND relrowsecurity AND relforcerowsecurity
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_policies WHERE schemaname = 'public'
          AND tablename = 'runtime_chat_runs'
          AND policyname = 'runtime_chat_run_scoped_execution'
          AND cmd = 'ALL'
          AND qual LIKE '%app.current_tenant_id%'
          AND qual LIKE '%app.current_user_id%'
          AND with_check LIKE '%app.current_tenant_id%'
          AND with_check LIKE '%app.current_user_id%'
    ) THEN
        RAISE EXCEPTION 'chat_retry_ledger_security_missing';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute WHERE attrelid = runs
          AND attname = 'retry_prepared_revision' AND atttypid = 'bigint'::regtype
          AND NOT attnotnull AND NOT attisdropped
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_attribute WHERE attrelid = runs
          AND attname = 'retry_prepared_at' AND atttypid = 'timestamptz'::regtype
          AND NOT attnotnull AND NOT attisdropped
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conrelid = runs
          AND conname = 'ck_runtime_chat_retry_receipt' AND contype = 'c' AND convalidated
    ) THEN
        RAISE EXCEPTION 'chat_retry_receipt_contract_missing: apply canonical migration 79';
    END IF;
    IF NOT has_table_privilege(current_user, runs, 'SELECT')
       OR NOT has_table_privilege(current_user, runs, 'UPDATE') THEN
        RAISE EXCEPTION 'chat_retry_ledger_runtime_privilege_missing';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute WHERE attrelid = runs
          AND attname = 'model_connection_selection' AND atttypid = 'jsonb'::regtype
          AND NOT attnotnull AND NOT attisdropped
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conrelid = runs
          AND conname = 'ck_runtime_chat_model_connection' AND contype = 'c' AND convalidated
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgrelid = runs
          AND tgname = 'runtime_chat_model_connection_immutable'
          AND tgenabled IN ('O', 'A') AND NOT tgisinternal
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_index WHERE indrelid = runs
          AND indexrelid = to_regclass('public.runtime_chat_runs_retry_model_idx')
          AND indisvalid AND indisready AND indislive
    ) THEN
        RAISE EXCEPTION 'chat_model_connection_contract_missing: apply canonical migration 89';
    END IF;
    RAISE NOTICE 'composer_draft_schema_ready';
END
$$;
SQL
