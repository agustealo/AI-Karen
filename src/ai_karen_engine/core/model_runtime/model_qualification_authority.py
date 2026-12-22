"""Model Runtime admission for the reserved semantic-extraction contract.

Inventory digests and model names do not attest the revision that executed a
request. No current structured endpoint can enforce that revision before
dispatch or attest it in its consumed completion. Consequently neither a
capability record nor ordinary structured-output authorization can admit this
contract. Keep the reservation here, rather than in another inference engine.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping, Sequence

if TYPE_CHECKING:
    from ai_karen_engine.core.expression.contracts import ExpressionTask

from .model_capabilities import ModelCapability

SEARCH_SEMANTIC_EXTRACTION_CAPABILITY = ModelCapability.SEARCH_SEMANTIC_EXTRACTION.value
SEARCH_SEMANTIC_EXTRACTION_SCHEMA_VERSION = "search_semantic_extraction_v1"
SEARCH_SEMANTIC_EXTRACTION_UNQUALIFIED = "semantic_extraction_unqualified"

_NAMESPACES = (
    SEARCH_SEMANTIC_EXTRACTION_CAPABILITY,
    "search.semantic_extraction",
    "karen.search.semantic_extraction",
)


class SearchSemanticExtractionUnqualified(PermissionError):
    """Reserved model contract without a trusted executed-revision grant."""


def is_search_semantic_extraction_claim(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    normalized = value.strip().casefold()
    return any(
        normalized == namespace
        or any(normalized.startswith(namespace + suffix) for suffix in (".", "_", "@", "-"))
        for namespace in _NAMESPACES
    )


def _reserved_schema(schema: Any) -> bool:
    """Identify the version marker in a root or composed response schema.

    Traverse only schema objects, not prose or arbitrary serialized strings.
    A cycle in a malformed in-process schema must not loop indefinitely.
    """
    pending = [schema]
    seen: set[int] = set()
    while pending:
        node = pending.pop()
        if not isinstance(node, (dict, list)) or id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, dict):
            properties = node.get("properties")
            version = properties.get("schema_version") if isinstance(properties, dict) else None
            if isinstance(version, dict):
                if is_search_semantic_extraction_claim(version.get("const")):
                    return True
                enum = version.get("enum")
                if isinstance(enum, list) and any(is_search_semantic_extraction_claim(v) for v in enum):
                    return True
            pending.extend(v for v in node.values() if isinstance(v, (dict, list)))
        else:
            pending.extend(v for v in node if isinstance(v, (dict, list)))
    return False


def require_qualified_search_model(
    *, task: ExpressionTask | None = None, response_schema: Any = None,
    messages: Sequence[Mapping[str, Any]] = (),
) -> None:
    """Reject an explicitly reserved purpose before routing or wire handoff.

    This is not an organic-language classifier: normal chat and unrelated
    structured contracts retain their existing policy. No caller-supplied
    digest, capability record, administrative role, or metadata can waive
    this boundary. A future positive admission must verify the actual
    executed revision using the original scoped transport authority.
    """
    from ai_karen_engine.services.response.response_contracts import SEMANTIC_EXTRACTION_SYSTEM

    if task is not None:
        metadata = task.metadata if isinstance(task.metadata, dict) else {}
        admission = task.execution_admission
        plan = getattr(admission, "plan", None)
        claims = (
            task.kind, task.response_mode, *task.required_capabilities,
            *task.required_provider_capabilities,
            *(metadata.get(key) for key in ("purpose", "execution_mode", "prompt_id", "capability")),
            *(getattr(plan, "allowed_capabilities", ()) or ()),
        )
        if (
            any(is_search_semantic_extraction_claim(claim) for claim in claims)
            or _reserved_schema(task.response_schema)
        ):
            raise SearchSemanticExtractionUnqualified(SEARCH_SEMANTIC_EXTRACTION_UNQUALIFIED)
        messages = (*messages, *task.messages)
    if _reserved_schema(response_schema) or any(
        isinstance(message, Mapping)
        and message.get("role") in ("system", "developer")
        and message.get("content") == SEMANTIC_EXTRACTION_SYSTEM
        for message in messages
    ):
        raise SearchSemanticExtractionUnqualified(SEARCH_SEMANTIC_EXTRACTION_UNQUALIFIED)
