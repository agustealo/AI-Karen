#!/usr/bin/env bash
set -euo pipefail

# Real fresh-worker production boot proof.
#
# This script owns the container-level first-run smoke contract. It intentionally
# uses the production API image, canonical Supabase migrations, a fresh database,
# and password-protected Redis rather than importing application services directly.
# The beta workflow and ad-hoc CI can call this same script without creating a
# second bootstrap implementation.

API_IMAGE="${KAREN_SMOKE_API_IMAGE:-ai-karen-api:beta}"
POSTGRES_IMAGE="${KAREN_SMOKE_POSTGRES_IMAGE:-pgvector/pgvector:pg16}"
REDIS_IMAGE="${KAREN_SMOKE_REDIS_IMAGE:-redis:7-alpine}"
HOST_PORT="${KAREN_SMOKE_API_PORT:-18000}"
SMOKE_ID="${GITHUB_RUN_ID:-local}-$$"
NETWORK="karen-beta-smoke-${SMOKE_ID}"
POSTGRES_CONTAINER="karen-beta-postgres-${SMOKE_ID}"
REDIS_CONTAINER="karen-beta-redis-${SMOKE_ID}"
API_CONTAINER="karen-beta-api-${SMOKE_ID}"
DB_NAME="karen_beta_smoke"
DB_USER="postgres"
DB_PASSWORD="BetaSmokeDb_9f7b3e2a"
REDIS_PASSWORD="BetaSmokeRedis_51d8a3c4"
JWT_SECRET="beta-smoke-jwt-7a94c120f6dd4a9cab3bb6c1c2f58a1d"
APP_SECRET="beta-smoke-app-72f3c8d9442e4c87a28a915bd63fc2cc"
EXTENSION_SECRET="beta-smoke-ext-9f3c1ad483204d30a4fa6ef531b6f42d"
ADMIN_EMAIL="beta-smoke-admin@example.invalid"
ADMIN_PASSWORD="BetaSmoke!Pass9Z"
ADMIN_NAME="Beta Smoke Owner"
BASE_URL="http://127.0.0.1:${HOST_PORT}"
COOKIE_JAR="$(mktemp)"
PLATFORM_COOKIE_JAR="$(mktemp)"
API_LOG="$(mktemp)"
DUPLICATE_BODY="$(mktemp)"
LIVE_MODEL_BASE_URL="${KAREN_SMOKE_LIVE_MODEL_BASE_URL:-}"
LIVE_MODEL_PROVIDER="${KAREN_SMOKE_LIVE_MODEL_PROVIDER:-lmstudio-desktop}"
LIVE_MODEL_NAME="${KAREN_SMOKE_LIVE_MODEL_NAME:-}"
LIVE_MODEL_TIMEOUT_SECONDS="${KAREN_SMOKE_LIVE_MODEL_TIMEOUT_SECONDS:-90}"
OLLAMA_SETTINGS_ONLY="${KAREN_SMOKE_ONLY_OLLAMA_SETTINGS:-false}"
FORMALIZATION_COMPARISON="${KAREN_SMOKE_FORMALIZATION_COMPARISON:-false}"
if [[ "${FORMALIZATION_COMPARISON}" != "true" && "${FORMALIZATION_COMPARISON}" != "false" ]]; then
  echo "Invalid formalization diagnostic opt-in" >&2
  exit 1
fi
if [[ "${FORMALIZATION_COMPARISON}" == "true" && ( "${OLLAMA_SETTINGS_ONLY}" != "true" ||
      "${KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF:-false}" != "true" ) ]]; then
  echo "Formalization diagnostic requires mandatory Ollama acceptance" >&2
  exit 1
fi
COMPACT_COMPARISON="${KAREN_SMOKE_COMPACT_COMPARISON:-false}"
if [[ "${COMPACT_COMPARISON}" != "true" && "${COMPACT_COMPARISON}" != "false" ]]; then
  echo "Invalid compact diagnostic opt-in" >&2
  exit 1
fi
if [[ "${COMPACT_COMPARISON}" == "true" && ( "${OLLAMA_SETTINGS_ONLY}" != "true" ||
      "${KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF:-false}" != "true" ) ]]; then
  echo "Compact diagnostic requires mandatory Ollama acceptance" >&2
  exit 1
fi
if [[ "${COMPACT_COMPARISON}" == "true" && "${FORMALIZATION_COMPARISON}" == "true" ]]; then
  echo "Select only one isolated assessment diagnostic" >&2
  exit 1
fi
REVIEWED_CANDIDATE_ELICITATION="${KAREN_SMOKE_REVIEWED_CANDIDATE_ELICITATION:-false}"
if [[ "${REVIEWED_CANDIDATE_ELICITATION}" != "true" && "${REVIEWED_CANDIDATE_ELICITATION}" != "false" ]]; then
  echo "Invalid reviewed candidate elicitation opt-in" >&2
  exit 1
fi
if [[ "${REVIEWED_CANDIDATE_ELICITATION}" == "true" && "${COMPACT_COMPARISON}" != "true" && "${FORMALIZATION_COMPARISON}" != "true" ]]; then
  echo "Reviewed candidate elicitation requires an isolated assessment diagnostic" >&2
  exit 1
fi
FIRST_RUN_BROWSER_PROOF="${KAREN_SMOKE_FIRST_RUN_BROWSER_PROOF:-false}"
if [[ "${FIRST_RUN_BROWSER_PROOF}" != "true" && "${FIRST_RUN_BROWSER_PROOF}" != "false" ]]; then
  echo "Invalid disposable first-run browser proof flag" >&2
  exit 1
fi
COMMS_BROWSER_PROOF="${KAREN_SMOKE_COMMS_BROWSER_PROOF:-false}"
STANDALONE_TASK_PROOF="${KAREN_SMOKE_STANDALONE_TASK_PROOF:-false}"
if [[ "${STANDALONE_TASK_PROOF}" != "true" && "${STANDALONE_TASK_PROOF}" != "false" ]]; then
  echo "Invalid standalone task proof flag" >&2
  exit 1
fi
if [[ "${STANDALONE_TASK_PROOF}" == "true" && -n "${LIVE_MODEL_BASE_URL}" ]]; then
  echo "Standalone save proof must not depend on live-model inference" >&2
  exit 1
fi
if [[ "${FIRST_RUN_BROWSER_PROOF}" == "true" && ( -n "${LIVE_MODEL_BASE_URL}" || "${COMMS_BROWSER_PROOF}" == "true" || "${STANDALONE_TASK_PROOF}" == "true" ) ]]; then
  echo "First-run browser recovery requires its own disposable smoke invocation" >&2
  exit 1
fi
if [[ "${COMMS_BROWSER_PROOF}" != "true" && "${COMMS_BROWSER_PROOF}" != "false" ]]; then
  echo "Invalid disposable Communications browser proof flag" >&2
  exit 1
fi
if [[ "${COMMS_BROWSER_PROOF}" == "true" && -n "${LIVE_MODEL_BASE_URL}" ]]; then
  echo "Communications fixture proof must not contact a live model" >&2
  exit 1
fi
if [[ "${OLLAMA_SETTINGS_ONLY}" == "true" && ( -z "${LIVE_MODEL_BASE_URL}" || ( "${LIVE_MODEL_PROVIDER}" != "ollama" && "${LIVE_MODEL_PROVIDER}" != "ollama-local" ) ) ]]; then
  echo "Ollama Settings-only proof requires a real Ollama endpoint and provider" >&2
  exit 1
fi

if command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="python3"
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN="python"
else
  echo "python is required for the production smoke harness" >&2
  exit 1
fi

cleanup() {
  rm -f "${COOKIE_JAR}" "${PLATFORM_COOKIE_JAR}" "${API_LOG}" "${DUPLICATE_BODY}"
  docker rm -f "${API_CONTAINER}" >/dev/null 2>&1 || true
  docker rm -f "${REDIS_CONTAINER}" >/dev/null 2>&1 || true
  docker rm -f "${POSTGRES_CONTAINER}" >/dev/null 2>&1 || true
  docker network rm "${NETWORK}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail_with_api_logs() {
  echo "production first-run smoke failed" >&2
  docker inspect "${API_CONTAINER}" --format='status={{.State.Status}} exit_code={{.State.ExitCode}} error={{.State.Error}}' >&2 || true
  docker logs "${API_CONTAINER}" >&2 || true
  exit 1
}

wait_for_command() {
  local description="$1"
  local attempts="$2"
  shift 2
  for ((attempt = 1; attempt <= attempts; attempt++)); do
    if "$@" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  echo "timed out waiting for ${description}" >&2
  return 1
}

api_env=(
  -e ENVIRONMENT=production
  -e DEBUG=false
  -e AUTH_DEV_MODE=false
  -e AUTH_ALLOW_DEV_LOGIN=false
  -e KARI_AUTH_BYPASS=false
  -e AUTH_ENABLE_SESSION_VALIDATION=true
  -e AUTH_AUTO_CREATE_TABLES=false
  -e AUTH_JWT_SECRET_KEY="${JWT_SECRET}"
  -e AUTH_SECRET_KEY="${APP_SECRET}"
  -e SECRET_KEY="${APP_SECRET}"
  -e EXTENSION_SECRET_KEY="${EXTENSION_SECRET}"
  -e EXTENSION_API_KEY="${EXTENSION_SECRET}"
  -e EXTENSION_DEV_BYPASS_ENABLED=false
  -e KARI_JOB_ENC_KEY="YmV0YS1zbW9rZS1qb2ItZW5jLWtleS0zMi1ieXRlISE="
  -e KARI_JOB_SIGNING_KEY="beta-smoke-job-sign-54c6a781d2e34f7ba90c13d8e5f624ab"
  -e KARI_MODEL_SIGNING_KEY="beta-smoke-model-sign-7e4a2c98f1364db5b0a7c21d9e6f83ab"
  -e KARI_FAST_STARTUP=false
  -e KARI_SKIP_STARTUP_CHECK=false
  -e KARI_SKIP_AUTO_INIT=false
  -e KARI_DEFER_ROUTER_WIRING=false
  -e KAREN_BUILTIN_VLLM_ENABLED=false
  -e WARMUP_LLM=false
  -e DATABASE_URL="postgresql://${DB_USER}:${DB_PASSWORD}@${POSTGRES_CONTAINER}:5432/${DB_NAME}"
  -e POSTGRES_URL="postgresql://${DB_USER}:${DB_PASSWORD}@${POSTGRES_CONTAINER}:5432/${DB_NAME}"
  -e AUTH_DATABASE_URL="postgresql+asyncpg://${DB_USER}:${DB_PASSWORD}@${POSTGRES_CONTAINER}:5432/${DB_NAME}"
  -e POSTGRES_HOST="${POSTGRES_CONTAINER}"
  -e POSTGRES_PORT=5432
  -e POSTGRES_USER="${DB_USER}"
  -e POSTGRES_PASSWORD="${DB_PASSWORD}"
  -e POSTGRES_DB="${DB_NAME}"
  -e DB_HOST="${POSTGRES_CONTAINER}"
  -e DB_PORT=5432
  -e DB_USER="${DB_USER}"
  -e DB_PASSWORD="${DB_PASSWORD}"
  -e DB_NAME="${DB_NAME}"
  -e DATABASE_PASSWORD="${DB_PASSWORD}"
  -e SSL_MODE=prefer
  -e REDIS_PASSWORD="${REDIS_PASSWORD}"
  -e REDIS_URL="redis://:${REDIS_PASSWORD}@${REDIS_CONTAINER}:6379/0"
  -e REDIS_HOST="${REDIS_CONTAINER}"
  -e REDIS_PORT=6379
  -e KAREN_MEDUSA_DISTRIBUTED_RUN_CONTROL_ENABLED=true
  -e KAREN_MEDUSA_RUN_REDIS_ADMISSION_RESERVE_BYTES=16777216
)

if [[ "${STANDALONE_TASK_PROOF}" == "true" ]]; then
  api_env+=(
    -e KARI_ENABLE_AG_UI_BRIDGE=true
    -e KARI_ENABLE_AG_UI_DURABLE_RUNS=true
    -e KARI_ENABLE_AG_UI_EVENT_JOURNAL=true
  )
fi

if [[ "${COMMS_BROWSER_PROOF}" == "true" ]]; then
  api_env+=(
    -e KAREN_SMOKE_COMMS_BROWSER_PROOF=true
    -e KARI_ENABLE_AG_UI_BRIDGE=true
    -e KARI_ENABLE_AG_UI_DURABLE_RUNS=true
    -e KARI_ENABLE_COMMUNICATIONS_TERMINAL_PRODUCER=true
    -e KARI_ENABLE_COMMUNICATIONS_INVALIDATION=true
    -e KARI_ENABLE_COMMUNICATIONS_INVALIDATION_WAIT=true
    -e KARI_COMMUNICATIONS_INVALIDATION_WAIT_SECONDS=15
  )
fi

if [[ -n "${LIVE_MODEL_BASE_URL}" ]]; then
  container_model_url="$("${PYTHON_BIN}" - "${LIVE_MODEL_BASE_URL}" <<'PY'
import sys
from urllib.parse import urlsplit, urlunsplit

raw = sys.argv[1].strip().rstrip("/")
parts = urlsplit(raw)
if (parts.hostname or "") in {"127.0.0.1", "localhost"}:
    netloc = "host.docker.internal"
    if parts.port:
        netloc += f":{parts.port}"
    parts = parts._replace(netloc=netloc)
print(urlunsplit(parts))
PY
)"
  case "${LIVE_MODEL_PROVIDER}" in
    lmstudio-desktop)
      api_env+=( -e LMSTUDIO_BASE_URL="${container_model_url}" )
      ;;
    ollama|ollama-local)
      api_env+=( -e OLLAMA_BASE_URL="${container_model_url}" )
      ;;
    llamacpp-server)
      api_env+=( -e LLAMACPP_BASE_URL="${container_model_url}" )
      ;;
    *)
      echo "unsupported production live-model provider: ${LIVE_MODEL_PROVIDER}" >&2
      exit 1
      ;;
  esac
fi

start_api() {
  : >"${API_LOG}"
  docker rm -f "${API_CONTAINER}" >/dev/null 2>&1 || true
  docker run -d \
    --name "${API_CONTAINER}" \
    --network "${NETWORK}" \
    --add-host "host.docker.internal:host-gateway" \
    -p "127.0.0.1:${HOST_PORT}:8000" \
    "${api_env[@]}" \
    "${API_IMAGE}" >/dev/null

  for ((attempt = 1; attempt <= 90; attempt++)); do
    if curl -fsS "${BASE_URL}/health/live" >/dev/null 2>&1; then
      break
    fi
    if [[ "$(docker inspect -f '{{.State.Running}}' "${API_CONTAINER}" 2>/dev/null || echo false)" != "true" ]]; then
      echo "production API container exited before liveness" >&2
      fail_with_api_logs
    fi
    if [[ "${attempt}" -eq 90 ]]; then
      echo "timed out waiting for production API liveness" >&2
      fail_with_api_logs
    fi
    sleep 2
  done

  if ! wait_for_command "production auth readiness" 30 curl -fsS "${BASE_URL}/api/auth/health"; then
    fail_with_api_logs
  fi
}

echo "[smoke] creating isolated Docker network"
docker network create "${NETWORK}" >/dev/null

echo "[smoke] starting fresh PostgreSQL + pgvector"
docker run -d \
  --name "${POSTGRES_CONTAINER}" \
  --network "${NETWORK}" \
  -e POSTGRES_USER="${DB_USER}" \
  -e POSTGRES_PASSWORD="${DB_PASSWORD}" \
  -e POSTGRES_DB="${DB_NAME}" \
  "${POSTGRES_IMAGE}" >/dev/null

if ! wait_for_command "PostgreSQL" 45 docker exec "${POSTGRES_CONTAINER}" pg_isready -U "${DB_USER}" -d "${DB_NAME}"; then
  docker logs "${POSTGRES_CONTAINER}" >&2 || true
  exit 1
fi

echo "[smoke] starting password-protected Redis"
docker run -d \
  --name "${REDIS_CONTAINER}" \
  --network "${NETWORK}" \
  "${REDIS_IMAGE}" \
  redis-server --requirepass "${REDIS_PASSWORD}" \
    --maxmemory 512mb --maxmemory-policy noeviction --appendonly yes --appendfsync always >/dev/null

if ! wait_for_command "Redis" 30 docker exec "${REDIS_CONTAINER}" redis-cli -a "${REDIS_PASSWORD}" ping; then
  docker logs "${REDIS_CONTAINER}" >&2 || true
  exit 1
fi

echo "[smoke] applying canonical migrations to an empty database"
while IFS= read -r migration; do
  echo "[smoke] migration $(basename "${migration}")"
  docker exec -i "${POSTGRES_CONTAINER}" \
    psql -v ON_ERROR_STOP=1 -U "${DB_USER}" -d "${DB_NAME}" <"${migration}"
done < <(find supabase/migrations -maxdepth 1 -type f -name '*.sql' | sort)

echo "[smoke] proving composer-draft schema, ownership constraints and forced RLS"
draft_schema_status="$(docker exec "${POSTGRES_CONTAINER}" \
  psql -At -v ON_ERROR_STOP=1 -U "${DB_USER}" -d "${DB_NAME}" \
  -c "SELECT CASE WHEN
    to_regclass('public.conversation_composer_drafts') IS NOT NULL
    AND EXISTS (
      SELECT 1 FROM pg_class
      WHERE oid = to_regclass('public.conversation_composer_drafts')
        AND relrowsecurity AND relforcerowsecurity
    )
    AND EXISTS (
      SELECT 1 FROM pg_constraint
      WHERE conrelid = to_regclass('public.conversation_composer_drafts')
        AND contype = 'p'
    )
    AND EXISTS (
      SELECT 1 FROM pg_policies
      WHERE schemaname = 'public'
        AND tablename = 'conversation_composer_drafts'
        AND policyname = 'conversation_composer_draft_owner'
        AND cmd = 'ALL'
    )
    AND EXISTS (
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = 'public'
        AND table_name = 'conversation_composer_drafts'
        AND column_name = 'revision'
        AND data_type = 'bigint'
    )
    THEN 'ready' ELSE 'missing_or_unsafe' END;")"
if [[ "${draft_schema_status}" != "ready" ]]; then
  echo "Canonical composer-draft schema is missing or its ownership safeguards are incomplete" >&2
  exit 1
fi

# Reuse the production schema preflight for the receipt contract, rather
# than maintain a second set of causal receipt predicates in smoke.
# This disposable smoke database uses its provisioned role; production
# deployment must additionally verify the actual runtime database role.
docker exec -i -e DATABASE_URL="postgresql://${DB_USER}:${DB_PASSWORD}@127.0.0.1:5432/${DB_NAME}" \
  "${POSTGRES_CONTAINER}" bash -s < scripts/deploy/verify-composer-draft-schema.sh

echo "[smoke] booting production API image"
start_api

echo "[smoke] proving production distributed Redis readiness and recovery"
assert_redis_ready() {
  local payload
  payload="$(curl -fsS --max-time 10 "${BASE_URL}/ready")"
  "${PYTHON_BIN}" - "${payload}" <<'PY'
import json
import sys

payload = json.loads(sys.argv[1])
assert payload["ready"] is True, payload
assert payload["status"] == "ready", payload
assert payload["components"]["redis"] == "ready", payload
redis = payload["checks"]["redis"]
assert redis == {
    "ready": True,
    "status": "healthy",
    "durability_status": "configuration_verified",
}, redis
PY
}

if ! wait_for_command "production operational readiness" 30 curl -fsS "${BASE_URL}/ready"; then
  fail_with_api_logs
fi
assert_redis_ready
# Mutate only the disposable, isolated smoke Redis. PING must still succeed.
[[ "$(docker exec "${REDIS_CONTAINER}" redis-cli -a "${REDIS_PASSWORD}" --raw \
  CONFIG SET maxmemory-policy allkeys-lru)" == "OK" ]]
[[ "$(docker exec "${REDIS_CONTAINER}" redis-cli -a "${REDIS_PASSWORD}" --raw ping)" == "PONG" ]]
blocked_redis_readiness="$(curl -sS --max-time 10 -w '\n%{http_code}' "${BASE_URL}/ready")"
curl -fsS --max-time 10 "${BASE_URL}/health/live" >/dev/null
[[ "$(docker exec "${REDIS_CONTAINER}" redis-cli -a "${REDIS_PASSWORD}" --raw \
  CONFIG SET maxmemory-policy noeviction)" == "OK" ]]
"${PYTHON_BIN}" - "${blocked_redis_readiness}" <<'PY'
import json
import sys

body, code = sys.argv[1].rsplit("\n", 1)
assert code == "503", code
payload = json.loads(body)["detail"]
assert payload["ready"] is False, payload
assert payload["components"]["redis"] == "not_ready", payload
assert payload["checks"]["redis"] == {
    "ready": False,
    "status": "durability_unsafe",
    "reason": "redis_eviction_policy_unsafe",
}, payload
PY
assert_redis_ready
echo "PRODUCTION REDIS DURABILITY READINESS PROOF PASSED"

echo "[smoke] rejecting known first-boot startup wiring faults"
startup_logs="$(docker logs "${API_CONTAINER}" 2>&1 || true)"
if grep -Fq "'PromptRegistry' object has no attribute 'get'" <<<"${startup_logs}"; then
  echo "extension discovery used retired PromptRegistry.get API" >&2
  fail_with_api_logs
fi
if grep -Fq "name 'RobotsPolicy' is not defined" <<<"${startup_logs}"; then
  echo "Crawl4AI started without RobotsPolicy wiring" >&2
  fail_with_api_logs
fi

echo "[smoke] proving access logs omit raw request query values"
privacy_marker="karen_privacy_probe_$("${PYTHON_BIN}" -c 'import secrets; print(secrets.token_hex(16))')"
privacy_before="$(docker logs "${API_CONTAINER}" 2>&1 | grep -Fc 'GET /health/live HTTP/' || true)"
curl -fsS "${BASE_URL}/health/live?search=${privacy_marker}&file_cursor=${privacy_marker}_cursor" >/dev/null
privacy_logs="$(docker logs "${API_CONTAINER}" 2>&1)"
if grep -Fq "$privacy_marker" <<<"$privacy_logs"; then
  echo "Request query value escaped the application logging privacy boundary" >&2
  exit 1
fi
privacy_after="$(grep -Fc 'GET /health/live HTTP/' <<<"$privacy_logs" || true)"
if (( privacy_after <= privacy_before )); then
  echo "Expected sanitized access record was not observed" >&2
  exit 1
fi
echo "PRODUCTION REQUEST TARGET PRIVACY PROOF PASSED"

echo "[smoke] proving empty installation reports first-run"
first_run_json="$(curl -fsS "${BASE_URL}/api/auth/first-run")"
"${PYTHON_BIN}" - "${first_run_json}" <<'PY'
import json
import sys
payload = json.loads(sys.argv[1])
assert payload.get("first_run_required") is True, payload
assert payload.get("message") == "First-run setup required", payload
PY

echo "[smoke] creating and authenticating first durable owner"
if [[ "${FIRST_RUN_BROWSER_PROOF}" == "true" ]]; then
  initial_owner_count="$(docker exec "${POSTGRES_CONTAINER}" \
    psql -At -U "${DB_USER}" -d "${DB_NAME}" \
    -c "SELECT COUNT(*) FROM auth_users;")"
  if [[ "${initial_owner_count}" != "0" ]]; then
    echo "First-run browser proof requires exactly zero durable users" >&2
    exit 1
  fi
  KAREN_FIRST_RUN_EMAIL="${ADMIN_EMAIL}" KAREN_FIRST_RUN_PASSWORD="${ADMIN_PASSWORD}" \
    KAREN_FIRST_RUN_NAME="${ADMIN_NAME}" KAREN_SMOKE_FIRST_RUN_BROWSER_PROOF=true \
    "${PYTHON_BIN}" scripts/ci/first_run_browser_smoke.py \
    --api-container "${API_CONTAINER}" --network "${NETWORK}" --api-url "${BASE_URL}"
  # Browser proved committed creation and cookie-authenticated recovery.
  # Reuse canonical login for the remaining unchanged HTTP/DB assertions.
  setup_json="$(curl -fsS -c "${COOKIE_JAR}" \
    -H 'Content-Type: application/json' \
    -d "{\"email\":\"${ADMIN_EMAIL}\",\"password\":\"${ADMIN_PASSWORD}\"}" \
    "${BASE_URL}/api/auth/login")"
else
setup_json="$(curl -fsS \
  -c "${COOKIE_JAR}" \
  -H 'Content-Type: application/json' \
  -d "{\"email\":\"${ADMIN_EMAIL}\",\"password\":\"${ADMIN_PASSWORD}\",\"confirm_password\":\"${ADMIN_PASSWORD}\",\"full_name\":\"${ADMIN_NAME}\"}" \
  "${BASE_URL}/api/auth/first-run/setup")"
fi
"${PYTHON_BIN}" - "${setup_json}" <<'PY'
import json
import sys
payload = json.loads(sys.argv[1])
user = payload.get("user") or {}
assert payload.get("access_token"), payload
assert payload.get("refresh_token"), payload
assert user.get("tenant_id"), payload
assert user.get("username"), payload
assert "admin" in [str(role).lower() for role in user.get("roles", [])], payload
assert "user" in [str(role).lower() for role in user.get("roles", [])], payload
PY

echo "[smoke] proving bootstrap is one-time"
duplicate_status="$(curl -sS \
  -o "${DUPLICATE_BODY}" \
  -w '%{http_code}' \
  -H 'Content-Type: application/json' \
  -d "{\"email\":\"duplicate@example.invalid\",\"password\":\"${ADMIN_PASSWORD}\",\"confirm_password\":\"${ADMIN_PASSWORD}\",\"full_name\":\"Duplicate Owner\"}" \
  "${BASE_URL}/api/auth/first-run/setup")"
if [[ "${duplicate_status}" != "400" ]]; then
  cat "${DUPLICATE_BODY}" >&2 || true
  echo "expected duplicate first-run setup to return HTTP 400, got ${duplicate_status}" >&2
  fail_with_api_logs
fi

admin_count="$(docker exec "${POSTGRES_CONTAINER}" \
  psql -At -U "${DB_USER}" -d "${DB_NAME}" \
  -c "SELECT COUNT(*) FROM auth_users;")"
if [[ "${admin_count}" != "1" ]]; then
  echo "expected exactly one durable bootstrap user, got ${admin_count}" >&2
  exit 1
fi

tenant_count="$(docker exec "${POSTGRES_CONTAINER}" \
  psql -At -U "${DB_USER}" -d "${DB_NAME}" \
  -c "SELECT COUNT(*) FROM tenants WHERE is_active = TRUE;")"
if [[ "${tenant_count}" -lt "1" ]]; then
  echo "expected at least one active durable tenant" >&2
  exit 1
fi

echo "[smoke] proving setup state and authenticated identity are queryable"
post_setup_json="$(curl -fsS "${BASE_URL}/api/auth/first-run")"
"${PYTHON_BIN}" - "${post_setup_json}" <<'PY'
import json
import sys
payload = json.loads(sys.argv[1])
assert payload.get("first_run_required") is False, payload
assert payload.get("message") == "System already configured", payload
PY

me_json="$(curl -fsS -b "${COOKIE_JAR}" "${BASE_URL}/api/auth/me")"
"${PYTHON_BIN}" - "${me_json}" "${ADMIN_EMAIL}" <<'PY'
import json
import sys
payload = json.loads(sys.argv[1])
expected_email = sys.argv[2]
roles = {str(role).lower() for role in payload.get("roles", [])}
assert payload.get("user_id"), payload
assert payload.get("email") == expected_email, payload
assert payload.get("tenant_id"), payload
assert payload.get("username"), payload
assert {"admin", "user"}.issubset(roles), payload
PY

echo "[smoke] restarting exact production image"
docker rm -f "${API_CONTAINER}" >/dev/null
start_api

echo "[smoke] proving durable owner and completed first-run state survive restart"
post_restart_first_run="$(curl -fsS "${BASE_URL}/api/auth/first-run")"
"${PYTHON_BIN}" - "${post_restart_first_run}" <<'PY'
import json
import sys
payload = json.loads(sys.argv[1])
assert payload.get("first_run_required") is False, payload
PY

login_json="$(curl -fsS \
  -c "${COOKIE_JAR}" \
  -H 'Content-Type: application/json' \
  -d "{\"email\":\"${ADMIN_EMAIL}\",\"password\":\"${ADMIN_PASSWORD}\"}" \
  "${BASE_URL}/api/auth/login")"
"${PYTHON_BIN}" - "${login_json}" <<'PY'
import json
import sys
payload = json.loads(sys.argv[1])
user = payload.get("user") or {}
assert payload.get("access_token"), payload
assert user.get("tenant_id"), payload
assert user.get("username"), payload
assert "admin" in [str(role).lower() for role in user.get("roles", [])], payload
PY

me_after_restart="$(curl -fsS -b "${COOKIE_JAR}" "${BASE_URL}/api/auth/me")"
"${PYTHON_BIN}" - "${me_after_restart}" "${ADMIN_EMAIL}" <<'PY'
import json
import sys
payload = json.loads(sys.argv[1])
expected_email = sys.argv[2]
roles = {str(role).lower() for role in payload.get("roles", [])}
assert payload.get("user_id"), payload
assert payload.get("email") == expected_email, payload
assert payload.get("tenant_id"), payload
assert payload.get("username"), payload
assert {"admin", "user"}.issubset(roles), payload
PY

echo "[smoke] proving authenticated composer draft CAS against production API"
draft_session_id="$("${PYTHON_BIN}" -c 'import uuid; print(uuid.uuid4())')"
draft_conversation_json="$(curl -fsS -X POST -b "${COOKIE_JAR}" \
  "${BASE_URL}/api/conversations/ensure-session/${draft_session_id}")"
draft_conversation_id="$(printf '%s' "${draft_conversation_json}" | \
  "${PYTHON_BIN}" -c 'import json, sys, uuid; print(uuid.UUID(json.load(sys.stdin)["id"]))')"
draft_endpoint="${BASE_URL}/api/conversations/${draft_conversation_id}/draft"

draft_initial_json="$(curl -fsS -b "${COOKIE_JAR}" "${draft_endpoint}")"
"${PYTHON_BIN}" - "${draft_initial_json}" <<'PY'
import json
import sys

draft = json.loads(sys.argv[1])
assert draft == {"text": "", "revision": 0}, draft
PY

draft_save_json="$(curl -fsS -X PUT -b "${COOKIE_JAR}" \
  -H 'Content-Type: application/json' \
  -d '{"text":"KCON-490 production draft persistence probe","expected_revision":0}' \
  "${draft_endpoint}")"
"${PYTHON_BIN}" - "${draft_save_json}" <<'PY'
import json
import sys

draft = json.loads(sys.argv[1])
assert draft == {
    "text": "KCON-490 production draft persistence probe",
    "revision": 1,
}, draft
PY

draft_clear_json="$(curl -fsS -X PUT -b "${COOKIE_JAR}" \
  -H 'Content-Type: application/json' \
  -d '{"text":"","expected_revision":1}' \
  "${draft_endpoint}")"
"${PYTHON_BIN}" - "${draft_clear_json}" <<'PY'
import json
import sys

assert json.loads(sys.argv[1]) == {"text": "", "revision": 2}
PY

draft_reloaded_json="$(curl -fsS -b "${COOKIE_JAR}" "${draft_endpoint}")"
"${PYTHON_BIN}" - "${draft_reloaded_json}" <<'PY'
import json
import sys

assert json.loads(sys.argv[1]) == {"text": "", "revision": 2}
PY

draft_stale_http="$(curl -sS -o /dev/null -w '%{http_code}' -X PUT \
  -b "${COOKIE_JAR}" -H 'Content-Type: application/json' \
  -d '{"text":"stale write must be rejected","expected_revision":1}' \
  "${draft_endpoint}")"
if [[ "${draft_stale_http}" != "409" ]]; then
  echo "Canonical draft CAS accepted a stale revision or returned an unexpected status" >&2
  exit 1
fi

draft_after_conflict_json="$(curl -fsS -b "${COOKIE_JAR}" "${draft_endpoint}")"
"${PYTHON_BIN}" - "${draft_after_conflict_json}" <<'PY'
import json
import sys

assert json.loads(sys.argv[1]) == {"text": "", "revision": 2}
PY

echo "[smoke] authenticated composer draft save-clear and stale-write refusal passed"

if [[ "${STANDALONE_TASK_PROOF}" == "true" ]]; then
  "${PYTHON_BIN}" scripts/ci/standalone_task_live_proof.py \
    --api-url "${BASE_URL}" --cookie-file "${COOKIE_JAR}" \
    --postgres-container "${POSTGRES_CONTAINER}" --db-user "${DB_USER}" --db-name "${DB_NAME}"
fi

if [[ -n "${LIVE_MODEL_BASE_URL}" && ( "${LIVE_MODEL_PROVIDER}" == "ollama" || "${LIVE_MODEL_PROVIDER}" == "ollama-local" ) ]]; then
  echo "[smoke] proving real Ollama Settings discovery, save, reload and unforced ChatRuntime execution"
  c3c_session=""
  c3c_args=()
  # Optional independent model switching proof on this disposable stack.
  # Do not replace or warm the original semantic/durable qualification run.
  if [[ -n "${KAREN_SMOKE_OLLAMA_SWITCH_MODEL:-}" ]]; then
    if [[ "${KAREN_SMOKE_ONLY_OLLAMA_SETTINGS:-false}" != "true" ||
          "${KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF:-false}" != "false" ||
          "${KAREN_SMOKE_DURABLE_STRATEGY_LIVE_PROOF:-false}" != "false" ||
          "${KAREN_SMOKE_VERIFIED_DURABLE_STRATEGY_LIVE_PROOF:-false}" != "false" ||
          -z "${LIVE_MODEL_NAME}" ]]; then
      echo "Model switching requires an isolated Settings-only smoke with explicit primary model" >&2
      exit 1
    fi
    c3c_args=(--switch-model "${KAREN_SMOKE_OLLAMA_SWITCH_MODEL}")
    export PYTHONPATH="src${PYTHONPATH:+:${PYTHONPATH}}"
  fi
  if [[ "${KAREN_SMOKE_DURABLE_STRATEGY_LIVE_PROOF:-false}" == "true" ]]; then
    # Keep the original unforced HTTP inference; give its session a local,
    # unique readback locator. The session never appears in CI output.
    c3c_session="kcog_c3c_$("${PYTHON_BIN}" -c 'import uuid; print(uuid.uuid4().hex)')"
    c3c_args=(--session-id "${c3c_session}")
  fi
  # A tenant administrator must not mutate shared provider infrastructure.
  # Provision a distinct platform principal ONLY inside this fresh disposable
  # database using canonical AuthService creation, never an HTTP role grant.
  platform_password="$("${PYTHON_BIN}" -c 'import secrets; print("Aa9!" + secrets.token_hex(24))')"
  platform_email="ollama-platform-smoke@example.invalid"
  smoke_tenant="$(printf '%s' "${me_after_restart}" | "${PYTHON_BIN}" -c 'import json,sys,uuid; print(uuid.UUID(json.load(sys.stdin)["tenant_id"]))')"
  smoke_owner="$(printf '%s' "${me_after_restart}" | "${PYTHON_BIN}" -c 'import json,sys,uuid; print(uuid.UUID(json.load(sys.stdin)["user_id"]))')"
  docker exec -i \
    -e KAREN_CI_OLLAMA_PLATFORM_FIXTURE=enabled \
    -e "KAREN_SMOKE_PLATFORM_PASSWORD=${platform_password}" \
    -e "KAREN_SMOKE_PLATFORM_EMAIL=${platform_email}" \
    -e "KAREN_SMOKE_PLATFORM_TENANT=${smoke_tenant}" \
    -e "KAREN_SMOKE_PLATFORM_OWNER=${smoke_owner}" \
    "${API_CONTAINER}" python - >/dev/null 2>&1 <<'PY' || {
import asyncio
import os
import uuid
from urllib.parse import urlsplit

async def main():
    expected = {
        "KAREN_CI_OLLAMA_PLATFORM_FIXTURE": "enabled",
        "ENVIRONMENT": "production",
        "AUTH_DEV_MODE": "false",
        "AUTH_ALLOW_DEV_LOGIN": "false",
        "KARI_AUTH_BYPASS": "false",
        "AUTH_ENABLE_SESSION_VALIDATION": "true",
    }
    if any(os.environ.get(key) != value for key, value in expected.items()):
        raise RuntimeError("Disposable platform fixture required")
    host = os.environ.get("POSTGRES_HOST", "")
    if not host.startswith("karen-beta-postgres-"):
        raise RuntimeError("Non-disposable database")
    for key in ("DATABASE_URL", "POSTGRES_URL", "AUTH_DATABASE_URL"):
        target = urlsplit(os.environ[key])
        if (target.hostname != host or target.port != 5432
                or target.path != "/karen_beta_smoke" or target.query or target.fragment):
            raise RuntimeError("Non-disposable database target")
    email = os.environ["KAREN_SMOKE_PLATFORM_EMAIL"]
    if email != "ollama-platform-smoke@example.invalid":
        raise RuntimeError("Unexpected fixture email")
    tenant = uuid.UUID(os.environ["KAREN_SMOKE_PLATFORM_TENANT"])
    owner = uuid.UUID(os.environ["KAREN_SMOKE_PLATFORM_OWNER"])

    from sqlalchemy import select, text
    from ai_karen_engine.auth.rbac_middleware import Role
    from ai_karen_engine.database.models import AuthUser
    from ai_karen_engine.persistence.postgres import get_postgres_engine
    from ai_karen_engine.services.auth.auth_service import AuthService, UserRole

    engine = get_postgres_engine()
    auth = AuthService()
    try:
        for url in (engine.engine.url, engine.async_engine.url, auth._get_db_client().async_engine.url):
            if url.host != host or url.database != "karen_beta_smoke" or url.port != 5432:
                raise RuntimeError("Resolved database is not disposable")
        async with engine.async_session_factory() as session:
            async with session.begin():
                if (await session.execute(text("SELECT current_database()"))).scalar_one() != "karen_beta_smoke":
                    raise RuntimeError("Unexpected database")
                accounts = (await session.execute(select(AuthUser))).scalars().all()
                if len(accounts) != 1:
                    raise RuntimeError("Fresh single-owner database required")
                current = accounts[0]
                if (current.user_id != owner or current.tenant_id != tenant
                        or set(current.roles or []) != {"admin", "user"} or not current.is_active):
                    raise RuntimeError("Original bootstrap identity not verified")
                fixture = await auth.create_user_in_transaction(
                    session, email=email, password=os.environ["KAREN_SMOKE_PLATFORM_PASSWORD"],
                    full_name="Disposable Ollama platform fixture", tenant_id=str(tenant),
                    roles=[Role.SUPER_ADMIN.value, UserRole.USER], is_verified=True,
                )
                if (fixture.id == str(owner) or fixture.tenant_id != str(tenant)
                        or set(fixture.roles) != {"super_admin", "user"} or not fixture.is_verified):
                    raise RuntimeError("Fixture role or identity not verified")
    finally:
        await auth.stop()
        await engine.cleanup()

asyncio.run(main())
PY
    echo "Disposable platform fixture creation failed" >&2
    exit 1
  }
  # The real login/session path must subsequently resolve the persisted roles.
  # The original owner cookie is untouched and remains the inference principal.
  curl -fsS -c "${PLATFORM_COOKIE_JAR}" \
    -H 'Content-Type: application/json' \
    -d "{\"email\":\"${platform_email}\",\"password\":\"${platform_password}\"}" \
    "${BASE_URL}/api/auth/login" >/dev/null
  unset platform_password
  "${PYTHON_BIN}" scripts/ci/ollama_settings_live_proof.py \
    --api-url "${BASE_URL}" \
    --ollama-url "${LIVE_MODEL_BASE_URL}" \
    --backend-ollama-url "${container_model_url}" \
    --cookie-file "${COOKIE_JAR}" \
    --platform-cookie-file "${PLATFORM_COOKIE_JAR}" \
    --model "${LIVE_MODEL_NAME}" \
    --timeout "${LIVE_MODEL_TIMEOUT_SECONDS}" "${c3c_args[@]}" || {
      # Report only pre-redacted runtime callsite diagnostics, never full API logs.
      docker logs "${API_CONTAINER}" 2>&1 | grep -F "ChatRuntime.execute failed; attempting canonical fallback; error_type=" | tail -n 3 >&2 || true
      # Match and emit only the allowlisted transport event fields, not the raw log line.
      docker logs "${API_CONTAINER}" 2>&1 | grep -oE 'provider_json_transport_interrupted outcome=(cancelled|provider_timeout) phase=(pre_handoff|awaiting_response_headers|reading_response_body|closing_response|closing_client) elapsed_ms=[0-9]+[.][0-9]{2} wire_elapsed_ms=(unobserved|[0-9]+[.][0-9]{2})' | tail -n 3 >&2 || true
      docker logs "${API_CONTAINER}" 2>&1 | grep -oE 'provider_json_interrupted_workload messages=[0-9]{1,4} content_chars=[0-9]{1,9} max_output_tokens=[0-9]{1,8} structured=(yes|no)' | tail -n 3 >&2 || true
      exit 1
    }
  if [[ "${KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF:-false}" == "true" ||
        "${KAREN_SMOKE_DURABLE_STRATEGY_LIVE_PROOF:-false}" == "true" ||
        "${KAREN_SMOKE_VERIFIED_DURABLE_STRATEGY_LIVE_PROOF:-false}" == "true" ]]; then
    # /api/auth/me was read after the real session-cookie login and verified
    # by the first-boot harness. Bind the isolated internal executor proof
    # to this same authorized principal, never a guessed tenant identity.
    mapfile -t dual_identity < <(
      printf '%s' "${me_after_restart}" |
        "${PYTHON_BIN}" -c 'import json,sys; p=json.load(sys.stdin); print(p["user_id"]); print(p["tenant_id"])'
    )
    if [[ "${#dual_identity[@]}" -ne 2 ||
          -z "${dual_identity[0]}" || -z "${dual_identity[1]}" ||
          -z "${LIVE_MODEL_NAME}" ]]; then
      echo "Live pair proof requires complete authenticated identity and installed model" >&2
      exit 1
    fi
  fi
  validated_live_principal() {
    local c3d_session_json
    c3d_session_json="$(curl -fsS -b "${COOKIE_JAR}" "${BASE_URL}/api/auth/validate-session")" || return 1
    "${PYTHON_BIN}" - "${me_after_restart}" "${c3d_session_json}" <<'PY'
import json
import sys

def deny():
    raise SystemExit("C3D authenticated principal contract unverified")

try:
    me = json.loads(sys.argv[1])
    envelope = json.loads(sys.argv[2])
    user = envelope.get("user")
    if not isinstance(me, dict) or not isinstance(user, dict):
        deny()
    if not (
        envelope.get("valid") is True
        and envelope.get("authenticated") is True
        and envelope.get("session_valid") is True
        and user.get("is_active") is True
        and me.get("is_active") is True
        and user.get("user_id") == me.get("user_id")
        and user.get("tenant_id") == me.get("tenant_id")
        and user.get("user_id")
        and user.get("tenant_id")
    ):
        deny()
    roles = user.get("roles")
    permissions = envelope.get("permissions")
    if not (
        type(roles) is list
        and 0 < len(roles) <= 32
        and type(permissions) is list
        and len(permissions) <= 256
        and type(me.get("roles")) is list
        and sorted(me["roles"]) == sorted(roles)
        and user.get("permissions") == permissions
        and all(type(item) is str and item and item.strip() == item and len(item) <= 128 for item in roles)
        and all(type(item) is str and item and item.strip() == item and len(item) <= 128 for item in permissions)
        and len(set(roles)) == len(roles)
        and len(set(permissions)) == len(permissions)
    ):
        deny()
    print(json.dumps({
        "user_id": user["user_id"],
        "tenant_id": user["tenant_id"],
        "roles": roles,
        "permissions": permissions,
        "is_active": user["is_active"],
        "authenticated": envelope["authenticated"],
        "session_valid": envelope["session_valid"],
    }, separators=(",", ":")))
except (KeyError, TypeError, ValueError, IndexError):
    deny()
PY

  }

  run_assessment_diagnostic() {
    local principal_json diagnostic_env diagnostic_entry
    principal_json="$(validated_live_principal)" || return 1
    # The exact production-image checkout includes these CI modules. Compare
    # source digests before importing; never execute a stale helper.
    local path expected actual
    for path in scripts/ci/verification_strategy_pair_live_proof.py scripts/ci/verification_strategy_durable_live_proof.py scripts/ci/premise_calibration_inventory.py scripts/ci/reviewed_formalization.py; do
      expected="$(sha256sum "$path" | cut -d ' ' -f 1)" || return 1
      actual="$(docker exec "${API_CONTAINER}" sha256sum "/app/$path" | cut -d ' ' -f 1)" || return 1
      [[ -n "$expected" && "$expected" == "$actual" ]] || return 1
    done
    if [[ "${COMPACT_COMPARISON}" == "true" ]]; then
      diagnostic_env=KAREN_CI_COMPACT_COMPARISON=enabled
      diagnostic_entry='from scripts.ci.verification_strategy_pair_live_proof import compact_comparison_main; raise SystemExit(compact_comparison_main())'
    elif [[ "${FORMALIZATION_COMPARISON}" == "true" ]]; then
      diagnostic_env=KAREN_CI_FORMALIZATION_COMPARISON=enabled
      diagnostic_entry='from scripts.ci.verification_strategy_pair_live_proof import comparison_main; raise SystemExit(comparison_main())'
    else
      return 1
    fi
    echo "[smoke] observing opt-in assessment comparison (not acceptance)"
    docker exec -i -w /app \
      -e KAREN_CI_DUAL_STRATEGY_PROOF=enabled \
      -e "$diagnostic_env" \
      -e "KAREN_CI_REVIEWED_CANDIDATE_ELICITATION=${REVIEWED_CANDIDATE_ELICITATION}" \
      -e "KAREN_CI_DUAL_USER_ID=${dual_identity[0]}" \
      -e "KAREN_CI_DUAL_TENANT_ID=${dual_identity[1]}" \
      -e "KAREN_CI_DUAL_MODEL=${LIVE_MODEL_NAME}" \
      -e "KAREN_CI_C3D_VALIDATED_PRINCIPAL=${principal_json}" \
      "${API_CONTAINER}" python -c "$diagnostic_entry"
  }
  run_baseline_pair() {
    # The streamed baseline imports its inventory from the production image.
    local path expected actual
    for path in scripts/ci/premise_calibration_inventory.py scripts/ci/reviewed_formalization.py; do
      expected="$(sha256sum "$path" | cut -d ' ' -f 1)" || return 1
      actual="$(docker exec "${API_CONTAINER}" sha256sum "/app/$path" | cut -d ' ' -f 1)" || return 1
      [[ -n "$expected" && "$expected" == "$actual" ]] || return 1
    done
    docker exec -i \
      -e KAREN_CI_DUAL_STRATEGY_PROOF=enabled \
      -e "KAREN_CI_DUAL_USER_ID=${dual_identity[0]}" \
      -e "KAREN_CI_DUAL_TENANT_ID=${dual_identity[1]}" \
      -e "KAREN_CI_DUAL_MODEL=${LIVE_MODEL_NAME}" \
      "${API_CONTAINER}" python - \
      < scripts/ci/verification_strategy_pair_live_proof.py
  }

  run_mandatory_pair_with_optional_diagnostic() {
    local baseline_status=0 baseline_log
    if [[ "${FORMALIZATION_COMPARISON}" != "true" && "${COMPACT_COMPARISON}" != "true" ]]; then
      run_baseline_pair
      return $?
    fi
    baseline_log="$(mktemp)" || return 1
    run_baseline_pair 2>"$baseline_log" || baseline_status=$?
    cat "$baseline_log" >&2
    if [[ "$baseline_status" -ne 0 ]]; then
      # Only a completed, known semantic failure permits an additional
      # diagnostic. Never launch another model after unknown execution,
      # admission, deadline, transport or native retirement failure.
      if "${PYTHON_BIN}" - "$baseline_log" <<'PY'
import json
import sys
from pathlib import Path

try:
    lines = Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()
    last = json.loads(lines[-1])
    terminal = last == {
        "status": "failed", "error_type": "LiveStrategyProofError",
        "error_code": "semantic_calibration_failed", "execution_stage": "unclassified",
    }
    # The baseline gate also fails for missing or malformed evidence.
    # Require the existing sanitized exact-coverage summary and every
    # consumed, revision-corroborated, valid calibration observation.
    records = []
    for line in lines[:-1]:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if type(record) is dict:
            records.append(record)
    summaries = [record["semantic_calibration_summary"] for record in records
                 if "semantic_calibration_summary" in record]
    rows = [record["semantic_calibration"] for record in records
            if "semantic_calibration" in record]
    summary = summaries[0] if len(summaries) == 1 else {}
    count = summary.get("case_count")
    labels = {"supported", "contradicted", "insufficient_evidence"}
    accepted = (
        terminal and type(count) is int and 0 < count <= 128
        and len(rows) == count
        and len({row["case_id"] for row in rows}) == count
        and type(summary.get("inventory_sha256")) is str
        and len(summary["inventory_sha256"]) == 64
        and all(
            row["suite_version"] == summary["version"]
            and row["inventory_sha256"] == summary["inventory_sha256"]
            and type(row["model_calls"]) is int and row["model_calls"] == 1
            and row["revision_scope"] == "matching_installed_and_post_execution_loaded_manifest"
            and row["provider_contract_status"] == "valid"
            and row["expected"] in labels and row["actual"] in labels
            and row["provider_actual"] in labels
            and row["provider_reported_label"] == row["provider_actual"]
            for row in rows
        )
        and all(
            summary[arm]["exact_coverage"] is True
            and summary[arm]["observed"] == count
            and summary[arm]["missing_cases"] == 0
            and summary[arm]["duplicate_observations"] == 0
            and summary[arm]["unknown_observations"] == 0
            and summary[arm]["correct"] == sum(row[field] == row["expected"] for row in rows)
            for arm, field in (("effective", "actual"), ("provider", "provider_actual"))
        )
        and (summary["effective"]["correct"] < count or summary["provider"]["correct"] < count)
    )
except (OSError, ValueError, IndexError, KeyError, TypeError, AttributeError):
    accepted = False
raise SystemExit(0 if accepted else 1)
PY
      then
        run_assessment_diagnostic || echo "[smoke] assessment diagnostic failed; baseline failure retained" >&2
      fi
      rm -f "$baseline_log"
      return "$baseline_status"
    fi
    rm -f "$baseline_log"
    return 0
  }

  if [[ "${KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF:-false}" == "true" ]]; then
    echo "[smoke] proving both independently policy-authorized response paths on installed Ollama"
    # Mandatory exact-source gate. Optional diagnostic cannot convert failure.
    run_mandatory_pair_with_optional_diagnostic
    echo "INDEPENDENT RESPONSE STRATEGY REAL-MODEL PROOF PASSED"
  fi
  if [[ "${KAREN_SMOKE_DURABLE_STRATEGY_LIVE_PROOF:-false}" == "true" ]]; then
    echo "[smoke] reading back the original authenticated Ollama transcript, strategy and outcome"
    docker exec -i \
      -e KAREN_CI_C3C_LINEAGE_PROOF=enabled \
      -e "KAREN_CI_C3C_USER_ID=${dual_identity[0]}" \
      -e "KAREN_CI_C3C_TENANT_ID=${dual_identity[1]}" \
      -e "KAREN_CI_C3C_SESSION_ID=${c3c_session}" \
      -e "KAREN_CI_C3C_MODEL=${LIVE_MODEL_NAME}" \
      "${API_CONTAINER}" python - \
      < scripts/ci/verification_strategy_durable_live_proof.py
    echo "REAL AUTHENTICATED DURABLE STRATEGY LINEAGE PROOF PASSED"
  fi
  if [[ "${KAREN_SMOKE_VERIFIED_DURABLE_STRATEGY_LIVE_PROOF:-false}" == "true" ]]; then
    echo "[smoke] proving full authorized verification, stream and nonstream durable lineage"
    # Read current privileges from the canonical, cookie-authenticated session,
    # not from caller hints or the first-run role assumptions.
    c3d_principal_json="$(validated_live_principal)"
    # Exact checked-out source, isolated CI-only authenticated principal.
    # No new HTTP route, shadow selector, secondary store or synthetic receipt.
    docker exec -i \
      -e KAREN_CI_C3D_VERIFIED_DURABLE_PROOF=enabled \
      -e "KAREN_CI_C3D_USER_ID=${dual_identity[0]}" \
      -e "KAREN_CI_C3D_TENANT_ID=${dual_identity[1]}" \
      -e "KAREN_CI_C3D_MODEL=${LIVE_MODEL_NAME}" \
      -e "KAREN_CI_C3D_VALIDATED_PRINCIPAL=${c3d_principal_json}" \
      "${API_CONTAINER}" python - \
      < scripts/ci/verification_strategy_durable_live_proof.py
    echo "REAL AUTHORIZED VERIFIED DURABLE STRATEGY PROOF PASSED"
  fi
  if [[ "${FORMALIZATION_COMPARISON}" == "true" || "${COMPACT_COMPARISON}" == "true" ]]; then
    run_assessment_diagnostic
  fi
  if [[ "${OLLAMA_SETTINGS_ONLY}" == "true" ]]; then
    echo "PRODUCTION OLLAMA SETTINGS-TO-RUNTIME LIVE PROOF PASSED"
    exit 0
  fi
fi

if [[ -n "${LIVE_MODEL_BASE_URL}" ]]; then
  echo "[smoke] proving two-turn ChatRuntime execution against configured live model"
  live_session="beta_live_${GITHUB_RUN_ID:-local}_$"
  live_token="KAREN_${GITHUB_RUN_ID:-local}_$_CONTINUITY"

  first_payload="$("${PYTHON_BIN}" - "${live_session}" "${LIVE_MODEL_PROVIDER}" "${LIVE_MODEL_NAME}" "${live_token}" <<'PY'
import json
import sys

session_id, provider, model, token = sys.argv[1:5]
payload = {
    "messages": [{
        "content": (
            "Remember this exact release token for the next turn: "
            f"{token}. Reply briefly and include the token exactly once."
        ),
        "message_type": "user",
    }],
    "preferred_llm_provider": provider,
    "temperature": 0.0,
    "max_tokens": 96,
    "stream": False,
    "session_id": session_id,
}
if model:
    payload["preferred_model"] = model
print(json.dumps(payload))
PY
)"

  first_response="$(curl -fsS --max-time "${LIVE_MODEL_TIMEOUT_SECONDS}" \
    -b "${COOKIE_JAR}" \
    -H 'Content-Type: application/json' \
    -d "${first_payload}" \
    "${BASE_URL}/api/chat")"

  "${PYTHON_BIN}" - "${first_response}" "${LIVE_MODEL_PROVIDER}" "${LIVE_MODEL_NAME}" "${live_token}" <<'PY'
import json
import sys

payload = json.loads(sys.argv[1])
expected_provider, expected_model, token = sys.argv[2:5]
content = str(payload.get("content") or "")
metadata = payload.get("metadata") or {}
assert content, payload
assert token in content, payload
assert payload.get("model") not in {None, "", "unknown"}, payload
assert metadata.get("actual_provider") == expected_provider, metadata
assert metadata.get("response_source") not in {"emergency", "unavailable"}, metadata
if expected_model:
    actual_model = str(metadata.get("actual_model") or payload.get("model") or "")
    assert actual_model, metadata
PY

  second_payload="$("${PYTHON_BIN}" - "${live_session}" "${LIVE_MODEL_PROVIDER}" "${LIVE_MODEL_NAME}" <<'PY'
import json
import sys

session_id, provider, model = sys.argv[1:4]
payload = {
    "messages": [{
        "content": (
            "What exact release token did I ask you to remember in the previous turn? "
            "Reply with that token and nothing else."
        ),
        "message_type": "user",
    }],
    "preferred_llm_provider": provider,
    "temperature": 0.0,
    "max_tokens": 64,
    "stream": False,
    "session_id": session_id,
}
if model:
    payload["preferred_model"] = model
print(json.dumps(payload))
PY
)"

  second_response="$(curl -fsS --max-time "${LIVE_MODEL_TIMEOUT_SECONDS}" \
    -b "${COOKIE_JAR}" \
    -H 'Content-Type: application/json' \
    -d "${second_payload}" \
    "${BASE_URL}/api/chat")"

  "${PYTHON_BIN}" - "${second_response}" "${LIVE_MODEL_PROVIDER}" "${live_token}" <<'PY'
import json
import sys

payload = json.loads(sys.argv[1])
expected_provider, token = sys.argv[2:4]
content = str(payload.get("content") or "").strip()
metadata = payload.get("metadata") or {}
assert token in content, payload
assert metadata.get("actual_provider") == expected_provider, metadata
assert metadata.get("response_source") not in {"emergency", "unavailable"}, metadata
PY

  transcript_json="$(curl -fsS -b "${COOKIE_JAR}" \
    "${BASE_URL}/api/conversations/by-session/${live_session}")"

  "${PYTHON_BIN}" - "${transcript_json}" "${live_token}" <<'PY'
import json
import sys

payload = json.loads(sys.argv[1])
token = sys.argv[2]
messages = payload.get("messages") or []
assert payload.get("message_count") == len(messages), payload
assert len(messages) >= 4, payload
roles = [str(message.get("role") or "").lower() for message in messages[-4:]]
assert roles == ["user", "assistant", "user", "assistant"], roles
assert token in str(messages[-4].get("content") or ""), messages[-4]
assert token in str(messages[-1].get("content") or ""), messages[-1]
PY

  # A fresh session must resolve the user's name from durable profile memory,
  # not from messages in the same conversation. No mocked profile or answer.
  name_session="beta_name_${GITHUB_RUN_ID:-local}_$"
  recall_session="beta_recall_${GITHUB_RUN_ID:-local}_$"
  expected_name="Aurelia${GITHUB_RUN_ID:-local}Proof"

  name_write_payload="$("${PYTHON_BIN}" - "${name_session}" "${LIVE_MODEL_PROVIDER}" "${LIVE_MODEL_NAME}" "${expected_name}" <<'PY'
import json
import sys

session_id, provider, model, name = sys.argv[1:5]
payload = {
    "messages": [{"content": f"My name is {name}.", "message_type": "user"}],
    "preferred_llm_provider": provider,
    "temperature": 0.0,
    "max_tokens": 96,
    "stream": False,
    "session_id": session_id,
}
if model:
    payload["preferred_model"] = model
print(json.dumps(payload))
PY
)"
  name_write_response="$(curl -fsS --max-time "${LIVE_MODEL_TIMEOUT_SECONDS}" \
    -b "${COOKIE_JAR}" -H 'Content-Type: application/json' \
    -d "${name_write_payload}" "${BASE_URL}/api/chat")"

  "${PYTHON_BIN}" - "${name_write_response}" "${LIVE_MODEL_PROVIDER}" <<'PY'
import json
import sys

response = json.loads(sys.argv[1])
metadata = response.get("metadata") or {}
assert response.get("content"), response
assert metadata.get("actual_provider") == sys.argv[2], metadata
assert metadata.get("response_source") not in {"emergency", "unavailable"}, metadata
assert metadata.get("memory_persistence_status") == "persisted", metadata
PY

  name_recall_payload="$("${PYTHON_BIN}" - "${recall_session}" "${LIVE_MODEL_PROVIDER}" "${LIVE_MODEL_NAME}" <<'PY'
import json
import sys

session_id, provider, model = sys.argv[1:4]
payload = {
    "messages": [{"content": "What's my name? Reply with my name.", "message_type": "user"}],
    "preferred_llm_provider": provider,
    "temperature": 0.0,
    "max_tokens": 96,
    "stream": False,
    "session_id": session_id,
}
if model:
    payload["preferred_model"] = model
print(json.dumps(payload))
PY
)"
  name_recall_response="$(curl -fsS --max-time "${LIVE_MODEL_TIMEOUT_SECONDS}" \
    -b "${COOKIE_JAR}" -H 'Content-Type: application/json' \
    -d "${name_recall_payload}" "${BASE_URL}/api/chat")"

  "${PYTHON_BIN}" - "${name_recall_response}" "${LIVE_MODEL_PROVIDER}" "${expected_name}" <<'PY'
import json
import sys

response = json.loads(sys.argv[1])
metadata = response.get("metadata") or {}
assert sys.argv[3] in str(response.get("content") or ""), response
assert metadata.get("actual_provider") == sys.argv[2], metadata
assert metadata.get("response_source") not in {"emergency", "unavailable"}, metadata
assert int(metadata.get("memory_recall_count") or 0) > 0, metadata
PY
  # Consumer incident regression: a short follow-up must not cause a long
  # invented biography. Keep this on the real authenticated ChatRuntime path.
  context_session="beta_context_${GITHUB_RUN_ID:-local}_$"
  context_payload="$("${PYTHON_BIN}" - "${context_session}" "${LIVE_MODEL_PROVIDER}" "${LIVE_MODEL_NAME}" <<'PY'
import json
import sys

session_id, provider, model = sys.argv[1:4]
payload = {
    "messages": [{
        "content": "I'm from Jamaica. I live in Detroit. My name is Zeus.",
        "message_type": "user",
    }],
    "preferred_llm_provider": provider,
    "temperature": 0.0,
    "max_tokens": 96,
    "stream": False,
    "session_id": session_id,
}
if model:
    payload["preferred_model"] = model
print(json.dumps(payload))
PY
)"
  curl -fsS --max-time "${LIVE_MODEL_TIMEOUT_SECONDS}" \
    -b "${COOKIE_JAR}" -H 'Content-Type: application/json' \
    -d "${context_payload}" "${BASE_URL}/api/chat" > /dev/null

  fragment_payload="$("${PYTHON_BIN}" - "${context_session}" "${LIVE_MODEL_PROVIDER}" "${LIVE_MODEL_NAME}" <<'PY'
import json
import sys

session_id, provider, model = sys.argv[1:4]
payload = {
    "messages": [{"content": "in detroit", "message_type": "user"}],
    "preferred_llm_provider": provider,
    "temperature": 0.0,
    # Intentionally omit max_tokens to exercise the actual runtime default.
    "stream": False,
    "session_id": session_id,
}
if model:
    payload["preferred_model"] = model
print(json.dumps(payload))
PY
)"
  fragment_response="$(curl -fsS --max-time "${LIVE_MODEL_TIMEOUT_SECONDS}" \
    -b "${COOKIE_JAR}" -H 'Content-Type: application/json' \
    -d "${fragment_payload}" "${BASE_URL}/api/chat")"

  "${PYTHON_BIN}" - "${fragment_response}" "${LIVE_MODEL_PROVIDER}" <<'PY'
import json
import re
import sys

response = json.loads(sys.argv[1])
content = str(response.get("content") or "").strip()
metadata = response.get("metadata") or {}
words = re.findall(r"[a-z]+", content.casefold())
assert words and len(words) <= 70, "Short-location follow-up produced excessive output"
assert "detroit" in words, "Model ignored user's most recent location"
assert not ({"romania", "zeph"} & set(words)), (
    "Model invented identities or locations absent from the authorized conversation"
)
assert metadata.get("actual_provider") == sys.argv[2], metadata
assert metadata.get("response_source") not in {"emergency", "unavailable"}, metadata
PY
  echo "PRODUCTION LIVE-MODEL SHORT-FOLLOW-UP GROUNDING PROOF PASSED"

  echo "PRODUCTION LIVE-MODEL CROSS-SESSION NAME RECALL PROOF PASSED"

  echo "PRODUCTION LIVE-MODEL TWO-TURN CHAT PROOF PASSED"
fi

if [[ "${COMMS_BROWSER_PROOF}" == "true" ]]; then
  tenant_id="$(printf '%s' "${me_after_restart}" | "${PYTHON_BIN}" -c 'import json,sys,uuid; print(uuid.UUID(json.load(sys.stdin)["tenant_id"]))')"
  "${PYTHON_BIN}" scripts/ci/communications_browser_smoke.py \
    --api-container "${API_CONTAINER}" --network "${NETWORK}" \
    --api-url "${BASE_URL}" --tenant-id "${tenant_id}"
fi

echo "PRODUCTION FIRST-RUN SMOKE PASSED"