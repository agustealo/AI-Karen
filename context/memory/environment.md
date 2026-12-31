# Environment memory

Stable facts about this local installation. Credentials are never recorded here; read them from the runtime source noted in the entry.

## Local stack

### Docker composition
- Status: active
- Scope: docker, postgres, redis, search
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `docker ps --format '{{.Names}}'`
- App containers running: `ai-karen-api`, `ai-karen-web`, `ai-karen-redis`, `ai-karen-searxng`. Database container: `supabase_db_karen-local` (primary PostgreSQL). Unrelated co-located projects (`supabase_db_thumbTackler`, `bukmatika-dev-postgres-1`, `supabase_db_Surrogate-Companion`, `kari-first-run-duckdb`) are not Karen's store.

### PostgreSQL access
- Status: active
- Scope: docker, postgres
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `docker exec supabase_db_karen-local env | grep POSTGRES` (re-run: `POSTGRES_DB=postgres`, `POSTGRES_USER=supabase_admin`)
- Role `supabase_admin`, database `postgres`. Read `POSTGRES_PASSWORD` from the container environment at runtime, never from memory files. Query pattern: `docker exec -e PGPASSWORD=... supabase_db_karen-local psql -U supabase_admin -d postgres`.

### Auth domain map
- Status: active
- Scope: auth, postgres
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `src/ai_karen_engine/services/auth/auth_service.py:129,1613,2169`
- Canonical auth service is `services/auth/auth_service.py` (`AuthService` at line 129; `_hash_password` at line 1613 using `self.config.bcrypt_rounds`; `is_first_run` at line 2169). `ai_karen_engine/auth/` holds middleware/contracts. Owner table is `auth_users`; `docs/FIRST_RUN.md` states first-run is not a recovery mechanism for configured installs.

### Admin credential recovery
- Status: active
- Scope: auth, docker
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `scripts/admin/update_admin_password.py:1-10`; `src/ai_karen_engine/services/auth/auth_service.py:1613`
- `scripts/admin/update_admin_password.py`, `create_admin.py`, and `update_first_admin_user.py` are retired no-ops by design. For an existing local account, recovery uses a direct `auth_users` bcrypt password-hash update generated inside `ai-karen-api` so bcrypt versions and `self.config.bcrypt_rounds` align.

## Toolchains

### Node.js and pnpm layout
- Status: active
- Scope: toolchains, frontend
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `which node pnpm hermes && node --version && pnpm --version`
- `~/.local/bin/node` is `v26.15.1` and `~/.local/bin/pnpm` is `12.31.0` (`~/.local/bin` precedes nvm on `PATH`). Re-check nvm/apt shadowing before debugging version mismatches.

### Hermes Agent CLI
- Status: active
- Scope: toolchains
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `/home/zeus/.local/bin/hermes`; `~/.hermes/hermes-agent/pm/lock.json` pins pnpm `12.15.0`; `./activate` present
- Installed as a git checkout at `~/.hermes/hermes-agent` (not an apt package). Updated via `hermes update`; repo `./activate` pins pnpm 12.15.0 and provisions the uv-managed Python runtime with pre-update snapshots for rollback.
