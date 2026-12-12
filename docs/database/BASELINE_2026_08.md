# AI KAREN PostgreSQL Production Baseline — 2026-08

## Authority

`supabase/migrations/` is the only primary PostgreSQL schema-evolution authority.

## Baseline mapping

| New baseline stage | Previous pre-production history |
| --- | --- |
| `01_core_persona_runtime` | `agui_chat_core`, `persona_persistence`, `chat_runtime_control_plane` |
| `02_auth_profile_finalization` | `fix_auth_user_schema`, `populate_missing_profile_fields` |
| `03_memory` | `memory_ledger`, `memory_convergence` |
| `04_tenant_security` | `conversation_tenant_scoping`, `row_level_security` |
| `05_schema_security_finalization` | `schema_corrections`, `embedding_provenance`, `rls_expansion` |
| `06_auth_refresh_history` | `auth_refresh_token_history` |
| `07_identity_vault` | Existing Identity Vault ORM schema moved under canonical migration authority |

The baseline intentionally preserves prior SQL ordering and semantics. Git history is the archive for the superseded migration files.

## Retired competing authorities

- `src/ai_karen_engine/database/migrations/`
- `src/ai_karen_engine/database/migration_manager.py`
- `src/ai_karen_engine/database/migration/`
- `docker/database/migrations/postgres/`
- `docker/database/scripts/migration-manager.py`
- `server/chat/migrations/`
- `server/migrations/`

DuckDB and other non-PostgreSQL stores remain separate recovery/schema domains and must be explicitly scoped as such.

## Production rule

Once this baseline is applied to a persistent environment, these files are immutable. Every subsequent schema change is a new forward-only Supabase migration. Application startup never runs schema migration or ORM `create_all`/`drop_all` for the primary PostgreSQL spine.

## Recovery

Production migration execution remains guarded by `scripts/deploy/migrate-production-database.sh`, which creates and verifies a PostgreSQL backup before applying migrations. Destructive recovery uses `scripts/deploy/database-restore.sh`.


## KROOT-01D.1 — Standalone root SQL retirement

The six standalone root SQL snapshots at `69bfdcb048e244123ec0e11f854d2a69be5e2c30` are preserved byte-for-byte
as historical text under `docs/archive/migrations/`. They are NOT migrations,
are not part of the supported installation or recovery path, and must not be
applied independently to any database. Use only the guarded canonical migration
command and its backup requirements.

| Historical snapshot (repository-root-relative) | Canonical declaration owner |
| --- | --- |
| `docs/archive/migrations/create_chat_runtime.sql.txt` | 01_core_persona_runtime |
| `docs/archive/migrations/create_core_tables.sql.txt` | 01_core_persona_runtime |
| `docs/archive/migrations/create_memory_items.sql.txt` | 01_core_persona_runtime; 03/05 evolution |
| `docs/archive/migrations/create_memory_tables.sql.txt` | 03_memory; subsequent memory migrations |
| `docs/archive/migrations/create_privacy.sql.txt` | 15_privacy_request_lifecycle |
| `docs/archive/migrations/create_rls_policies.sql.txt` | 04/05 tenant security; 09 memory graph; 25 profile-fact RLS |

Source census: 38 distinct table names, ten policy names mapped to canonical
migration declarations. That does not establish DDL equivalence or prove
that a database previously initialized by the snapshots is safe to upgrade.
The existing database baseline contract now rejects root SQL resurrection,
checks historical declaration coverage, and audits literal tracked references
to displaced snapshots. The baseline workflow also applies the unchanged
migration chain on disposable pgvector PostgreSQL and checks final catalog
table/policy presence, enabled RLS and nonempty read/write policy expressions.
This is a fresh-chain catalog test, not a policy-behavior test, a production
upgrade, or full schema equivalence proof. Any existing database with
uncertain migration history requires operator-led read-only inventory,
backup and recovery qualification before migration.

No migration contents, production schema, grants, recovery data, or deployed
service are modified by this change. Qualification is pending exact-head CI
and review. The six corresponding root-debt exceptions are removed now that
the independent root governance PR has landed; both guards remain mandatory.
