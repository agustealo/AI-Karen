from uuid import uuid4

import pytest

from ai_karen_engine.core.expression.catalog import ScopedExpression, discover_expressions
from ai_karen_engine.core.expression.contracts import ExpressionDefinition


def definition(identifier="research"):
    return ExpressionDefinition(identifier, 1, "Research", "Investigate evidence")


def test_discovery_isolates_tenants_and_personal_owners():
    tenant, other, user, stranger = (uuid4() for _ in range(4))
    system = ScopedExpression(definition(), "system")
    workspace = ScopedExpression(definition(), "workspace", tenant)
    personal = ScopedExpression(definition(), "personal", tenant, user, False)
    records = [system, workspace, personal,
               ScopedExpression(definition(), "workspace", other),
               ScopedExpression(definition(), "personal", tenant, stranger),
               ScopedExpression(definition(), "personal", other, user)]
    result = discover_expressions(records, tenant_id=tenant, user_id=user)
    assert result == (personal, system, workspace)
    assert len({item.identity for item in result}) == 3
    assert not result[0].enabled


def test_duplicate_identity_rejected_even_if_disabled():
    tenant, user = uuid4(), uuid4()
    record = ScopedExpression(definition(), "workspace", tenant)
    with pytest.raises(ValueError):
        discover_expressions([record, record], tenant_id=tenant, user_id=user)


@pytest.mark.parametrize("scope,enabled", [("system", False), ("workspace", True), ("personal", True)])
def test_foundational_expression_cannot_be_shadowed_or_disabled(scope, enabled):
    with pytest.raises(ValueError):
        ScopedExpression(definition("conversation"), scope,
                         None if scope == "system" else uuid4(),
                         uuid4() if scope == "personal" else None, enabled)


def test_invalid_principal_rejected():
    with pytest.raises(ValueError):
        discover_expressions([], tenant_id=None, user_id=uuid4())


def test_invalid_ownership_rejected():
    with pytest.raises(ValueError):
        ScopedExpression(definition(), "system", uuid4())


@pytest.mark.parametrize("enabled,chat_status,optional_present,expected", [
    (True, "enabled", True, "registered"),
    (True, "enabled", False, "optional_missing"),
    (True, "disabled", True, "required_missing"),
    (True, "deprecated", True, "required_missing"),
    (True, None, False, "required_missing"),
    (False, "enabled", True, "definition_disabled"),
])
def test_capability_assessment_is_registry_evidence_only(enabled, chat_status, optional_present, expected):
    from ai_karen_engine.core.ai_runtime.capability_registry import CapabilityRegistry
    from ai_karen_engine.core.ai_runtime.capability_types import CapabilityDefinition, CapabilityId, CapabilityStatus
    from ai_karen_engine.core.expression.catalog import assess_capability_registration

    registry = CapabilityRegistry()
    if chat_status is not None:
        registry.register(CapabilityDefinition(CapabilityId.CHAT_GENERATE, "Chat", "Chat",
                                               status=CapabilityStatus(chat_status)))
    if optional_present:
        registry.register(CapabilityDefinition(CapabilityId.TEXT_SUMMARIZE, "Summary", "Summary"))
    record = ScopedExpression(ExpressionDefinition("research", 1, "Research", "Investigate",
                              ("chat.generate",), ("text.summarize",)), "system", enabled=enabled)
    result = assess_capability_registration(record, registry)
    assert result.state == expected
    assert result.missing_required == (() if chat_status == "enabled" else ("chat.generate",))
    assert result.missing_optional == (() if optional_present else ("text.summarize",))
