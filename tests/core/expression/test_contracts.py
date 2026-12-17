from ai_karen_engine.core.expression.contracts import ExpressionTask

def test_expression_task_contract():
    t = ExpressionTask(task_id='1', kind='chat', messages=[], response_mode='text', required_capabilities=[], forbidden_capabilities=[])
    assert t.timeout_ms == 30000


import pytest

from ai_karen_engine.core.expression.contracts import (
    ExpressionPreference,
    resolve_expression_preference,
)


@pytest.mark.parametrize("personal,workspace,expected", [
    (None, None, "disabled"),
    ("inherit", None, "disabled"),
    (None, "automatic", "automatic"),
    ("inherit", "automatic", "automatic"),
    ("disabled", "automatic", "disabled"),
    ("automatic", "disabled", "disabled"),
    ("automatic", None, "automatic"),
])
def test_optional_expression_inheritance(personal, workspace, expected):
    def preference(mode):
        return ExpressionPreference(mode=mode) if mode is not None else None
    assert resolve_expression_preference(
        preference(personal), preference(workspace)
    ).mode == expected


@pytest.mark.parametrize("kwargs", [
    {"mode": "custom"},
    {"mode": "custom", "provider": "local"},
    {"mode": "custom", "provider": "local", "model": " "},
    {"mode": "custom", "provider": "local", "model": "bad\\nmodel"},
    {"mode": "automatic", "provider": "local", "model": "model"},
    {"mode": "disabled", "model": "model"},
    {"mode": "unknown"},
])
def test_invalid_expression_preference(kwargs):
    with pytest.raises(ValueError):
        ExpressionPreference(**kwargs)


def test_custom_expression_pair_is_not_combined_with_workspace_pair():
    personal = ExpressionPreference("custom", "local", "personal-model")
    workspace = ExpressionPreference("custom", "other", "workspace-model")
    assert resolve_expression_preference(personal, workspace) is personal
    assert resolve_expression_preference(None, workspace) is workspace
    assert resolve_expression_preference(
        personal, ExpressionPreference("disabled")
    ).mode == "disabled"
