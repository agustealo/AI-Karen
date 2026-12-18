"""Request-scoped definition projection; no storage or execution authority."""
from dataclasses import dataclass
from typing import Iterable, Literal
from uuid import UUID

from .contracts import ExpressionDefinition

Scope = Literal["system", "workspace", "personal"]


@dataclass(frozen=True, slots=True)
class ScopedExpression:
    definition: ExpressionDefinition
    scope: Scope
    tenant_id: UUID | None = None
    user_id: UUID | None = None
    enabled: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.definition, ExpressionDefinition):
            raise ValueError("Invalid definition")
        if type(self.enabled) is not bool:
            raise ValueError("Invalid lifecycle state")
        if self.scope == "system":
            valid = self.tenant_id is None and self.user_id is None
        elif self.scope == "workspace":
            valid = isinstance(self.tenant_id, UUID) and self.user_id is None
        elif self.scope == "personal":
            valid = isinstance(self.tenant_id, UUID) and isinstance(self.user_id, UUID)
        else:
            valid = False
        if not valid or any(value is not None and value.int == 0 for value in (self.tenant_id, self.user_id)):
            raise ValueError("Invalid Expression ownership")
        if self.definition.expression_id == "automatic":
            raise ValueError("Automatic is a selection mode, not a definition")
        if self.definition.expression_id == "conversation" and (
            self.scope != "system" or not self.enabled
        ):
            raise ValueError("Conversation is foundational")

    @property
    def identity(self) -> tuple[Scope, UUID | None, UUID | None, str]:
        return self.scope, self.tenant_id, self.user_id, self.definition.expression_id


def discover_expressions(
    records: Iterable[ScopedExpression], *, tenant_id: UUID, user_id: UUID
) -> tuple[ScopedExpression, ...]:
    """Project trusted repository records for an authenticated principal.

    Callers must authenticate and authorize the principal before loading records.
    Visibility does not imply capability availability or execution authorization.
    Duplicate current identities fail closed rather than shadowing definitions.
    """
    if (not isinstance(tenant_id, UUID) or not isinstance(user_id, UUID)
            or tenant_id.int == 0 or user_id.int == 0):
        raise ValueError("Authenticated scope required")
    visible = {}
    for record in records:
        if record.scope != "system" and record.tenant_id != tenant_id:
            continue
        if record.scope == "personal" and record.user_id != user_id:
            continue
        if record.identity in visible:
            raise ValueError("Duplicate current Expression identity")
        visible[record.identity] = record
    return tuple(sorted(visible.values(), key=lambda item: (
        item.scope, item.definition.expression_id
    )))
