"""Real authenticated Ollama Settings -> discovery -> default ChatRuntime proof.

The production first-boot smoke owns authentication and deployment. This check
uses its authenticated session and a running Ollama daemon. No mock responses,
provider overrides on the chat call, or guessed model identifiers are allowed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import uuid
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit


class LiveProofError(RuntimeError):
    """A real integration assertion failed."""

    def __init__(self, message: str, *, http_status: str | None = None, curl_returncode: int | None = None):
        super().__init__(message)
        self.http_status = http_status
        self.curl_returncode = curl_returncode


def native_ollama_root(base_url: str) -> str:
    """Map an Ollama inference URL to the native API root without guessing a host."""
    parsed = urlsplit(base_url.strip().rstrip("/"))
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise LiveProofError("Invalid Ollama endpoint")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise LiveProofError("Ollama endpoint contains unsupported credentials or parameters")
    path = parsed.path.rstrip("/")
    if path.endswith(("/v1", "/api")):
        path = path.rsplit("/", 1)[0]
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", "")).rstrip("/")


def installed_models(payload: dict[str, Any]) -> list[str]:
    models = payload.get("models")
    if not isinstance(models, list):
        raise LiveProofError("Ollama /api/tags did not return an installed-model list")
    names: list[str] = []
    for item in models:
        if not isinstance(item, dict):
            raise LiveProofError("Malformed native Ollama model record")
        name = str(item.get("name") or item.get("model") or "").strip()
        if not name:
            raise LiveProofError("Native Ollama inventory contains an unnamed model")
        names.append(name)
    if len(set(names)) != len(names):
        raise LiveProofError("Native Ollama inventory contains duplicate model names")
    return names


def assert_inventory_matches(native: list[str], discovered: dict[str, Any]) -> None:
    if discovered.get("provider") != "ollama":
        raise LiveProofError("Karen discovery returned the wrong provider")
    listed = discovered.get("models")
    if not isinstance(listed, list):
        raise LiveProofError("Karen discovery did not return a model list")
    names: list[str] = []
    for entry in listed:
        if not isinstance(entry, dict) or entry.get("is_installed") is not True:
            raise LiveProofError("Karen discovery claimed unverified Ollama inventory")
        name = str(entry.get("id") or "").strip()
        if not name:
            raise LiveProofError("Karen discovery contained an unnamed model")
        names.append(name)
    if len(names) != len(set(names)) or set(names) != set(native):
        raise LiveProofError(
            "Karen's installed Ollama model IDs differ from the daemon's /api/tags"
        )


def assert_saved_selection(
    payload: dict[str, Any], model: str, *, expected_base_url: str,
) -> None:
    if payload.get("selected_provider") != "ollama" or payload.get("selected_model") != model:
        raise LiveProofError("Saved model settings were not returned by the backend")
    provider = next(
        (p for p in payload.get("providers", []) if p.get("id") == "ollama"),
        None,
    )
    if not provider or provider.get("selected_model") != model:
        raise LiveProofError("Per-provider Ollama selection did not persist")
    if provider.get("runtime_source") != "host":
        raise LiveProofError("Ollama runtime source was not retained")
    # Settings persists the exact submitted endpoint. A matching model and
    # source label alone cannot certify that the connection target survived.
    if provider.get("base_url") != expected_base_url:
        raise LiveProofError("Saved Ollama endpoint did not round-trip")
    if payload.get("chat_response_mode") != "non_streaming":
        raise LiveProofError("Chat response mode did not round-trip")


def assert_chat_catalog_matches(
    native: list[str], catalog: dict[str, Any], selected: str,
) -> None:
    """Chat composer catalog must expose the same installed Ollama IDs."""
    provider = next(
        (item for item in catalog.get("providers", []) if item.get("id") == "ollama"),
        None,
    )
    if not provider:
        raise LiveProofError("Ollama is missing from the chat provider picker")
    entries = provider.get("models")
    if not isinstance(entries, list):
        raise LiveProofError("Chat provider model picker has no model inventory")
    ids = [str(item.get("id") or "") for item in entries]
    if len(ids) != len(set(ids)) or set(ids) != set(native):
        raise LiveProofError("Chat model inventory differs from installed Ollama models")
    if any(item.get("available") is not True for item in entries):
        raise LiveProofError("Chat model picker marked an installed Ollama model unavailable")
    if provider.get("selected_model") != selected:
        raise LiveProofError("Chat model picker did not honor the selected Ollama model")
    if catalog.get("default_provider") != "ollama" or catalog.get("default_model") != selected:
        raise LiveProofError("Chat runtime catalog defaults diverged from saved Settings")


def assert_default_runtime_response(payload: dict[str, Any], model: str) -> dict[str, str]:
    metadata = payload.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise LiveProofError("Default ChatRuntime did not return runtime provenance")
    if not str(payload.get("content") or "").strip():
        # Emit diagnostics only, never assistant content, prompts, credentials
        # or private conversation data into CI logs.
        fields = ("actual_provider", "actual_model", "response_source",
                  "failure_category", "degradation_reason", "fallback_level")
        diagnostic = {name: metadata.get(name) for name in fields}
        # Typed, low-cardinality envelope evidence only. Never print content,
        # messages, arbitrary metadata, identifiers or exception arguments.
        # A zero-token gate is not provider failure. Classify its envelope
        # without revealing any gate text, user identity, or private payload.
        diagnostic["has_gate_response"] = payload.get("gate_response") is not None
        diagnostic["has_approval"] = payload.get("approval") is not None
        diagnostic["has_error"] = payload.get("error") is not None
        diagnostic["response_keys"] = sorted(set(payload).intersection({
            "content", "status", "metadata", "gate_response", "approval",
            "error", "detail", "message", "model", "provider",
        }))
        diagnostic["http_response_shape"] = (
            "messages" if isinstance(payload.get("messages"), list)
            else "content" if "content" in payload else "other"
        )
        diagnostic["status_class"] = (
            str(payload.get("status")) if payload.get("status") in
            {"success", "error", "failed", "gate", "completed", "unavailable", "partial"}
            else "other"
        )
        diagnostic["runtime_metadata_fields"] = sorted(
            key for key in (
                "execution_topology", "execution_mode", "topology",
                "reasoning_status", "agent_status", "runtime_engine",
                "provider_attempts", "gate_response", "provider_selection",
                "status", "response_source", "requested_provider",
                "requested_model", "actual_provider", "actual_model",
            ) if key in metadata
        )
        diagnostic["content_type"] = (
            "string" if isinstance(payload.get("content"), str)
            else "null" if payload.get("content") is None else "other"
        )
        diagnostic["content_nonempty"] = bool(str(payload.get("content") or "").strip())
        diagnostic["error_code_class"] = (
            str(metadata.get("error_code")) if metadata.get("error_code") in
            {"PERSONA_HISTORY_SCOPE_DENIED", "CHAT_RUNTIME_GATED", "CHAT_EXECUTION_FAILED", "APPROVAL_REQUIRED"}
            else "other"
        )
        raise LiveProofError(
            "Default ChatRuntime did not produce an assistant response; "
            + json.dumps(diagnostic, sort_keys=True, default=str)
        )
    provider = str(metadata.get("actual_provider") or "").strip()
    actual_model = str(metadata.get("actual_model") or payload.get("model") or "").strip()
    if provider not in {"ollama", "ollama-local"} or actual_model != model:
        # Only emit typed, low-cardinality routing classifications to CI.
        # Never log model names, raw metadata, prompt text or credentials.
        permitted_providers = {
            "ollama", "ollama-local", "local", "vllm", "transformers",
            "lmstudio-desktop", "llamacpp-server",
            "builtin_vllm", "builtin_transformers", "openai",
            "reasoning_executor", "fallback",
        }
        permitted_sources = {
            "model", "model_stream", "runtime", "provider_runtime",
            "fallback_provider_runtime", "reasoning", "workflow", "unavailable",
            "emergency", "static", "mock",
        }
        source = metadata.get("response_source")
        diagnostics = {
            "observed_provider_class": (
                provider if provider in permitted_providers else "other"
            ),
            "selected_model_matched": actual_model == model,
            "source_class": (
                source if isinstance(source, str) and source in permitted_sources
                else "other"
            ),
            "fallback_active": metadata.get("fallback_level") not in (None, 0, "0"),
            "degraded": metadata.get("degraded_mode") is True,
            "requested_model_matched": metadata.get("requested_model") == model,
            "requested_provider_is_ollama": metadata.get("requested_provider") in {
                "ollama", "ollama-local",
            },
            "actual_provider_present": bool(provider),
            "actual_model_present": bool(actual_model),
            "model_selection_source": (
                metadata.get("model_selection_source")
                if metadata.get("model_selection_source") in {
                    "application_settings", "explicit_runtime_or_user",
                    "runtime_default", "provider_router",
                } else "other"
            ),
            "persona_history_scope_denied": (
                metadata.get("error_code") == "PERSONA_HISTORY_SCOPE_DENIED"
            ),
            # A closed, privacy-safe classification of the failed handoff.
            # Never disclose prompts, model IDs, raw evidence or arbitrary
            # diagnostics in CI output.
            "reasoning_activation_class": (
                metadata.get("reasoning_activation")
                if metadata.get("reasoning_activation") in {
                    "core_defaults", "runtime_composed"
                } else "other"
            ),
            "reasoning_status_class": (
                metadata.get("reasoning_status")
                if metadata.get("reasoning_status") in {
                    "success", "completed", "partial", "abstained",
                    "failed", "budget_exhausted"
                } else "other"
            ),
            "reasoning_modes_class": sorted({
                mode for mode in (metadata.get("reasoning_modes") or [])
                if isinstance(mode, str) and mode in {
                    "verification", "causal", "counterfactual",
                    "soft_exploration", "deductive", "inductive",
                    "abductive", "metacognition", "reflection",
                    "refinement", "critical_thinking",
                }
            }) if isinstance(metadata.get("reasoning_modes"), list) else [],
            "reasoning_model_calls_class": (
                "zero" if metadata.get("reasoning_model_calls") == 0
                else "nonzero" if isinstance(metadata.get("reasoning_model_calls"), int)
                else "unavailable"
            ),
            "reasoning_generation_mode_class": (
                "model_after_authorized_reasoning"
                if metadata.get("reasoning_generation_mode")
                   == "model_after_authorized_reasoning"
                else "other"
            ),
            "reasoning_degradation_reason_present": bool(
                metadata.get("degradation_reason")
            ),
        }
        raise LiveProofError(
            "Default ChatRuntime ignored the saved Ollama selection or fell back; "
            + json.dumps(diagnostics, sort_keys=True)
        )
    if metadata.get("response_source") in {"emergency", "unavailable", "mock", "static"}:
        raise LiveProofError("ChatRuntime reported a non-model response source")
    fallback_level = int(metadata.get("fallback_level") or 0)
    truncated = metadata.get("finish_reason") == "length" and metadata.get("output_truncated") is True
    expected_truncation = (
        truncated and metadata.get("degraded_mode") is True
        and metadata.get("degradation_reason") == "output_token_limit"
    )
    if (
        fallback_level != 0
        or (metadata.get("degraded_mode") is True and not expected_truncation)
        or (truncated and not expected_truncation)
        or (metadata.get("output_truncated") is True and not expected_truncation)
    ):
        diagnostic = {
            "degradation_reason": metadata.get("degradation_reason"),
            "finish_reason": metadata.get("finish_reason"),
            "output_truncated": metadata.get("output_truncated"),
            "fallback_level": fallback_level,
        }
        raise LiveProofError(
            "ChatRuntime took an unverified degraded or fallback path: "
            + json.dumps(diagnostic, sort_keys=True, default=str)
        )
    return {"actual_provider": provider, "actual_model": actual_model}



def observed_chat_workload(payload: dict[str, Any], http_elapsed_ms: float) -> dict[str, Any]:
    """Allowlisted observations from the successful authenticated chat response.

    Missing or malformed telemetry stays unavailable; no prompt, response text,
    identifiers, arbitrary metadata, or inferred provider token counts are emitted.
    Timings are reported by their respective owners, not daemon compute timings.
    """
    def mapping(value: Any) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    def tokens(value: Any) -> int | None:
        return value if type(value) is int and 0 <= value <= 10_000_000 else None

    def duration(value: Any) -> float | None:
        if type(value) not in (int, float) or not 0 <= value <= 3_600_000:
            return None
        return round(value, 2)

    metadata = mapping(payload.get("metadata"))
    usage = mapping(metadata.get("usage"))
    prompt = mapping(metadata.get("prompt_telemetry"))
    estimated = tokens(prompt.get("estimated_input_tokens"))
    breakdown = None
    if prompt.get("source") == "prompt_runtime_estimate" and estimated is not None:
        supplied = mapping(prompt.get("breakdown"))
        fields = ("system", "memory", "tools", "messages", "overhead")
        candidate = {key: tokens(supplied.get(key)) for key in fields}
        if all(value is not None for value in candidate.values()) and sum(candidate.values()) == estimated:
            breakdown = candidate
    assembled_shape = None
    if prompt.get("source") == "prompt_runtime_estimate":
        supplied_shape = mapping(prompt.get("assembled_shape"))
        shape_fields = ("messages", "prefix_messages", "request_messages",
                        "content_chars", "fixed_contract_chars", "other_prefix_chars",
                        "request_chars")
        shape = {key: supplied_shape.get(key) for key in shape_fields}
        if (
            all(type(value) is int and 0 <= value <= 100_000_000
                for value in shape.values())
            and 1 <= shape["prefix_messages"] <= shape["messages"] <= 4096
            and shape["prefix_messages"] + shape["request_messages"] == shape["messages"]
            and shape["fixed_contract_chars"] > 0
            and shape["fixed_contract_chars"] + shape["other_prefix_chars"]
                + shape["request_chars"] == shape["content_chars"]
        ):
            assembled_shape = shape
    spans = metadata.get("execution_spans")
    generation_ms = None
    if isinstance(spans, list) and len(spans) <= 64:
        matches = [
            span for span in spans if isinstance(span, dict)
            and span.get("name") == "provider_generation"
            and span.get("source") == "expression_gateway"
        ]
        if len(matches) == 1:
            generation_ms = duration(matches[0].get("duration_ms"))
    finish = metadata.get("finish_reason")
    return {
        "scope": "authenticated_chat_response_metadata_not_native_daemon_timing",
        "http_elapsed_ms": duration(http_elapsed_ms),
        "estimated_input_tokens": estimated,
        "estimated_input_breakdown": breakdown,
        "assembled_prompt_shape": assembled_shape,
        "reported_prompt_tokens": tokens(usage.get("prompt_tokens")),
        "reported_completion_tokens": tokens(usage.get("completion_tokens")),
        "reported_total_tokens": tokens(usage.get("total_tokens")),
        "prompt_assembly_ms": duration(prompt.get("assembly_duration_ms")),
        "expression_gateway_generation_ms": generation_ms,
        "finish_reason": finish if isinstance(finish, str) and finish in {"stop", "length"} else None,
    }


def _request(
    url: str,
    *,
    timeout: int,
    cookies: str | None = None,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Use the same curl cookie jar/auth transport as the production boot harness.
    args = ["curl", "--silent", "--show-error", "--fail-with-body",
            "--write-out", "\n%{http_code}",
            "--max-time", str(timeout), "--header", "Accept: application/json"]
    if cookies is not None:
        args.extend(["--cookie", cookies])
    if body is not None:
        args.extend(["--header", "Content-Type: application/json",
                     "--data-binary", json.dumps(body), "--request", method])
    else:
        args.extend(["--request", method])
    args.append(url)
    try:
        completed = subprocess.run(args, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise LiveProofError("curl is required by the production smoke harness") from exc
    # curl writes the response body first, then its own final status field.
    # Never print the body/stderr: even an error response can contain secrets.
    response_body, separator, status_text = completed.stdout.rpartition("\n")
    http_status = (
        status_text if separator and len(status_text) == 3
        and status_text.isascii() and status_text.isdecimal()
        and (status_text == "000" or 100 <= int(status_text) <= 599)
        else "unknown"
    )
    if completed.returncode:
        raise LiveProofError(
            f"Live endpoint request failed: {method} {urlsplit(url).path} "
            f"(curl exit {completed.returncode}; HTTP {http_status})",
            http_status=http_status, curl_returncode=completed.returncode,
        )
    if http_status == "unknown" or not 200 <= int(http_status) <= 299:
        raise LiveProofError("Live endpoint returned an unverified HTTP success status")
    try:
        result = json.loads(response_body)
    except json.JSONDecodeError as exc:
        raise LiveProofError("Live endpoint returned invalid JSON") from exc
    if not isinstance(result, dict):
        raise LiveProofError("Live endpoint returned a non-object response")
    return result


def run(
    *,
    api_url: str,
    ollama_url: str,
    backend_ollama_url: str,
    cookie_file: str,
    platform_cookie_file: str,
    configured_model: str,
    timeout: int,
    session_id: str | None = None,
    require_switch_terminal: bool = False,
) -> dict[str, Any]:
    api = api_url.rstrip("/")
    native_root = native_ollama_root(ollama_url)
    # Reject incorrectly configured endpoints before making authenticated requests.
    native_ollama_root(backend_ollama_url)

    native = installed_models(_request(f"{native_root}/api/tags", timeout=timeout))
    if not native:
        raise LiveProofError("Ollama is reachable but has no installed models")
    if configured_model and configured_model not in native:
        raise LiveProofError("Configured Ollama smoke model is not installed")
    selected = configured_model or sorted(native)[0]

    if cookie_file == platform_cookie_file:
        raise LiveProofError("Distinct tenant and platform sessions required")
    tenant_actor = _request(f"{api}/api/auth/me", timeout=timeout, cookies=cookie_file)
    platform_actor = _request(f"{api}/api/auth/me", timeout=timeout, cookies=platform_cookie_file)
    if not (
        tenant_actor.get("user_id") and platform_actor.get("user_id")
        and tenant_actor["user_id"] != platform_actor["user_id"]
        and tenant_actor.get("tenant_id") and tenant_actor["tenant_id"] == platform_actor.get("tenant_id")
        and set(tenant_actor.get("roles") or []) == {"admin", "user"}
        and set(platform_actor.get("roles") or []) == {"super_admin", "user"}
        and tenant_actor.get("is_active") is True and platform_actor.get("is_active") is True
    ):
        raise LiveProofError("Distinct authenticated authority roles were not verified")
    before = _request(f"{api}/api/settings/model", timeout=timeout, cookies=cookie_file)
    ollama = next((p for p in before.get("providers", []) if p.get("id") == "ollama"), None)
    if not ollama or ollama.get("enabled") is not True:
        raise LiveProofError("Ollama is missing or disabled in backend Settings")
    host = next(
        (option for option in (ollama.get("runtime_options") or [])
         if option.get("source") == "host"),
        None,
    )
    if not host or host.get("available") is not True:
        raise LiveProofError("Configured Ollama host was not detected as available")

    discovery_url = (
        f"{api}/api/settings/model/providers/ollama/models"
        f"?base_url={quote(backend_ollama_url, safe='')}"
    )
    discovered = _request(discovery_url, timeout=timeout, cookies=cookie_file)
    assert_inventory_matches(native, discovered)

    infrastructure = {
        "provider": "ollama", "base_url": backend_ollama_url, "runtime_source": "host",
    }
    receipt = before.get("workspace_preference")
    if not isinstance(receipt, dict) or receipt.get("role") != "conversation" or (
        receipt.get("runtime_authorized") is not False
        or type(receipt.get("revision")) is not int
        or not 0 <= receipt["revision"] < 2**53 - 1
    ):
        raise LiveProofError("Workspace model preference revision unavailable")
    update = {
        "provider": "ollama", "model": selected, "chat_response_mode": "non_streaming",
        "workspace_mode": "custom", "expected_workspace_revision": receipt["revision"],
    }

    def workspace_snapshot(payload):
        return tuple(payload.get(key) for key in (
            "selected_provider", "selected_model", "chat_response_mode", "workspace_preference",
        ))

    def connection_snapshot(payload):
        row = next((p for p in payload.get("providers", []) if p.get("id") == "ollama"), None)
        if row is None:
            raise LiveProofError("Ollama connection state unavailable")
        return row.get("base_url"), row.get("runtime_source"), row.get("selected_model")

    # Preserve the original mixed payload as a negative real-session proof.
    try:
        _request(f"{api}/api/settings/model", timeout=timeout, cookies=cookie_file,
                 method="PUT", body={**infrastructure, **update})
    except LiveProofError as exc:
        if exc.http_status != "403" or exc.curl_returncode != 22:
            raise
    else:
        raise LiveProofError("Tenant administrator unexpectedly changed shared infrastructure")
    denied = _request(f"{api}/api/settings/model", timeout=timeout, cookies=cookie_file)
    if workspace_snapshot(denied) != workspace_snapshot(before) or connection_snapshot(denied) != connection_snapshot(before):
        raise LiveProofError("Denied mixed settings request changed observed state")

    # The separate platform actor must positively persist the original
    # infrastructure fields; tenant selection still uses the original owner.
    connection = _request(f"{api}/api/settings/model", timeout=timeout,
                          cookies=platform_cookie_file, method="PUT", body=infrastructure)
    if connection_snapshot(connection)[:2] != (backend_ollama_url, "host"):
        raise LiveProofError("Platform connection settings did not round-trip")
    connected = _request(f"{api}/api/settings/model", timeout=timeout, cookies=cookie_file)
    if (connection_snapshot(connected)[:2] != (backend_ollama_url, "host")
            or workspace_snapshot(connected) != workspace_snapshot(before)
            or connection_snapshot(connected)[2] != connection_snapshot(before)[2]):
        raise LiveProofError("Platform connection update changed workspace defaults or failed persistence")

    saved = _request(
        f"{api}/api/settings/model", timeout=timeout, cookies=cookie_file,
        method="PUT", body=update,
    )
    assert_saved_selection(saved, selected, expected_base_url=backend_ollama_url)
    reloaded = _request(f"{api}/api/settings/model", timeout=timeout, cookies=cookie_file)
    assert_saved_selection(reloaded, selected, expected_base_url=backend_ollama_url)
    expected_receipt = {
        "role": "conversation", "revision": receipt["revision"] + 1,
        "mode": "custom", "model_selection": {"provider": "ollama", "model": selected},
        "runtime_authorized": False,
    }
    if saved.get("workspace_preference") != expected_receipt or reloaded.get("workspace_preference") != expected_receipt:
        raise LiveProofError("Workspace revision did not round-trip")

    chat_catalog = _request(
        f"{api}/api/runtime/providers", timeout=timeout, cookies=cookie_file,
    )
    assert_chat_catalog_matches(native, chat_catalog, selected)

    # Do NOT supply preferred_llm_provider or preferred_model here.
    # This proves that the saved Settings choice reaches the actual runtime.
    # An optional caller-owned session allows an independent, read-only
    # PostgreSQL evidence probe without making another inference request.
    if session_id is not None and not (
        session_id.startswith("kcog_c3c_")
        and len(session_id) == len("kcog_c3c_") + 32
        and all(char in "0123456789abcdef" for char in session_id[9:])
    ):
        raise LiveProofError("Invalid governed durable proof session")
    chat_started = time.perf_counter()
    response = _request(
        f"{api}/api/chat", timeout=timeout, cookies=cookie_file,
        method="POST",
        body={
            "messages": [{"content": "In one sentence, explain what a lighthouse does for ships at night.", "message_type": "user"}],
            "session_id": session_id or f"ollama_settings_{uuid.uuid4().hex}",
            "max_tokens": 512,
            "temperature": 0.0,
            "stream": False,
        },
    )
    chat_elapsed_ms = (time.perf_counter() - chat_started) * 1000.0
    provenance = assert_default_runtime_response(response, selected)
    if require_switch_terminal:
        metadata = response.get("metadata") or {}
        if not (
            metadata.get("actual_model") == selected
            and metadata.get("response_source") in ("model", "model_stream", "provider_runtime")
            and type(metadata.get("fallback_level")) is int
            and metadata["fallback_level"] == 0
            and metadata.get("degraded_mode") is False
            and metadata.get("finish_reason") == "stop"
            and metadata.get("output_truncated") in (None, False)
        ):
            raise LiveProofError("Model switch lacks normal nonfallback completion provenance")
    return {
        "status": "passed",
        "verification": "authenticated_ollama_settings_to_default_chat_runtime",
        "tenant_infrastructure_denial_verified": True,
        "platform_infrastructure_save_verified": True,
        "installed_model_count": len(native),
        "chat_catalog_model_count": len(native),
        "selected_model": selected,
        "observed_chat_workload": observed_chat_workload(response, chat_elapsed_ms),
        **provenance,
    }


def _switch_inventory(
    native_url: str, *, models: tuple[str, str], timeout: int,
) -> dict[str, str]:
    # Reuse the canonical native manifest parser. The optional switching mode
    # needs the checkout's src on PYTHONPATH; the ordinary proof remains stdlib-only.
    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        parse_ollama_revision_inventory,
    )

    payload = _request(f"{native_ollama_root(native_url)}/api/tags", timeout=timeout)
    native = installed_models(payload)
    if any(model not in native for model in models):
        raise LiveProofError("Both switching models must be installed")
    try:
        observations = {
            row.model_id: row.manifest_sha256
            for row in parse_ollama_revision_inventory(payload)
        }
    except ValueError as exc:
        raise LiveProofError("Switching inventory identity is invalid") from exc
    first, second = (observations.get(model) for model in models)
    if first is None or second is None or first == second:
        raise LiveProofError("Switching requires two distinct installed manifest identities")
    return {models[0]: first, models[1]: second}


def run_switching(
    *,
    api_url: str,
    ollama_url: str,
    backend_ollama_url: str,
    cookie_file: str,
    platform_cookie_file: str,
    configured_model: str,
    switch_model: str,
    timeout: int,
) -> dict[str, Any]:
    """Disposable authenticated A/B/A proof; not a production settings editor.

    Each stage reuses the original discovery, PUT/GET, catalog and unforced
    inference path. Stop at first failure; never retry to turn failure green.
    The caller owns disposal of the temporary stack even on failure.
    """
    if not configured_model or not switch_model or configured_model == switch_model:
        raise LiveProofError("Switching requires two explicit distinct model IDs")
    if timeout <= 0:
        raise LiveProofError("Timeout must be positive")
    models = (configured_model, switch_model)
    initial = _switch_inventory(ollama_url, models=models, timeout=timeout)
    stages = []
    for ordinal, model in enumerate((*models, configured_model), start=1):
        result = run(
            api_url=api_url, ollama_url=ollama_url,
            backend_ollama_url=backend_ollama_url, cookie_file=cookie_file,
            platform_cookie_file=platform_cookie_file, configured_model=model, timeout=timeout, require_switch_terminal=True,
        )
        if _switch_inventory(ollama_url, models=models, timeout=timeout) != initial:
            raise LiveProofError("Installed model manifest changed during switching")
        stages.append({
            "stage": ordinal,
            "selected_model": result["selected_model"],
            "actual_model": result["actual_model"],
            "actual_provider": result["actual_provider"],
            "observed_chat_workload": result["observed_chat_workload"],
        })
    return {
        "status": "passed",
        "verification": "authenticated_ollama_settings_model_switch_aba",
        "installed_manifest_identity_consistent": True,
        "distinct_installed_manifests": True,
        "executed_model_revision_proven": False,
        "stages": stages,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--ollama-url", required=True)
    parser.add_argument("--backend-ollama-url", required=True)
    parser.add_argument("--cookie-file", required=True)
    parser.add_argument("--platform-cookie-file", required=True)
    parser.add_argument("--model", default="")
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--session-id", default=None)
    parser.add_argument("--switch-model", default=None,
                        help="Second installed model; disposable authenticated A/B/A proof only")
    args = parser.parse_args()
    try:
        if args.timeout <= 0:
            raise LiveProofError("Timeout must be positive")
        if args.switch_model is not None:
            if args.session_id is not None:
                raise LiveProofError("Switching cannot reuse a durable proof session")
            result = run_switching(
                api_url=args.api_url, ollama_url=args.ollama_url,
                backend_ollama_url=args.backend_ollama_url,
                cookie_file=args.cookie_file, platform_cookie_file=args.platform_cookie_file,
                configured_model=args.model.strip(),
                switch_model=args.switch_model.strip(), timeout=args.timeout,
            )
        else:
            result = run(
                api_url=args.api_url, ollama_url=args.ollama_url,
                backend_ollama_url=args.backend_ollama_url,
                cookie_file=args.cookie_file, platform_cookie_file=args.platform_cookie_file,
                configured_model=args.model.strip(),
                timeout=args.timeout, session_id=args.session_id,
            )
    except (LiveProofError, ValueError) as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__,
                          "message": str(exc)}, sort_keys=True), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
