from __future__ import annotations

from pathlib import Path


CHAT_RUNTIME_PATH = Path("src/ai_karen_engine/core/runtime/chat_runtime.py")


def _chat_runtime_source() -> str:
    return CHAT_RUNTIME_PATH.read_text(encoding="utf-8")


def test_chat_runtime_plan_preserves_authorized_reasoning_modes_and_model_budget() -> None:
    source = _chat_runtime_source()

    assert "max_model_calls=decision.max_model_calls" in source
    assert "max_reasoning_steps=decision.max_steps" in source
    assert "reasoning_modes=list(decision.reasoning_modes)" in source
    assert "reasoning_modes=[decision.reasoning_depth]" not in source


def test_chat_runtime_reasoning_request_uses_activation_modes_not_capabilities() -> None:
    source = _chat_runtime_source()

    assert "get_runtime_reasoning_bridge().activate(" in source
    assert "reasoning_modes=list(activation.reasoning_modes)" in source
    assert "reasoning_modes=list(decision.required_capabilities)" not in source


def test_chat_runtime_uses_pre_dispatch_reasoning_step_accounting() -> None:
    import ast

    source = _chat_runtime_source()
    runtime = next(
        node for node in ast.parse(source).body
        if isinstance(node, ast.ClassDef) and node.name == "ChatRuntime"
    )
    method = next(
        node for node in runtime.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_run_reasoning"
    )
    body = ast.get_source_segment(source, method)
    assert body is not None
    assert 'result.diagnostics.get("model_calls", 0)' in body
    assert "await meter.consume_model_call()" in body
    assert "canonical_request, plan, context, execution_meter=meter" in body
    assert "consumed_steps = meter.reasoning_steps - steps_before" in body
    assert 'result.diagnostics.get("steps", 0)' not in body
    assert "await meter.consume_reasoning_step()" not in body


def test_reasoning_strategy_cannot_override_observed_model_receipt() -> None:
    """The dependency-light cognitive gate guards provenance construction."""
    import ast
    tree = ast.parse(_chat_runtime_source())
    run_reasoning = next(
        node for cls in ast.walk(tree)
        if isinstance(cls, ast.ClassDef) and cls.name == "ChatRuntime"
        for node in cls.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_run_reasoning"
    )
    receipt = next(
        node.value for node in ast.walk(run_reasoning)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "provider_meta" for target in node.targets)
    )
    assert isinstance(receipt, ast.Dict)
    fields = {
        key.value: value
        for key, value in zip(receipt.keys, receipt.values)
        if isinstance(key, ast.Constant) and isinstance(key.value, str)
    }
    assert isinstance(fields["actual_provider"], ast.Constant)
    assert fields["actual_provider"].value is None
    assert isinstance(fields["actual_model"], ast.Constant)
    assert fields["actual_model"].value is None
    assert isinstance(fields["response_source"], ast.Constant)
    assert fields["response_source"].value == "reasoning"
    # A configured strategy may describe its target, but its metadata must
    # never be spread over the canonical execution receipt.
    assert not any(
        isinstance(key, ast.Constant) and key.value in {"actual_provider", "actual_model"}
        and isinstance(value, ast.Call)
        for key, value in zip(receipt.keys, receipt.values)
    )
    exclusions = [
        comparison.comparators[0]
        for comparison in ast.walk(receipt)
        if isinstance(comparison, ast.Compare)
        and any(isinstance(op, ast.NotIn) for op in comparison.ops)
        and isinstance(comparison.left, ast.Name)
        and comparison.left.id == "key"
        and len(comparison.comparators) == 1
        and isinstance(comparison.comparators[0], ast.Set)
    ]
    assert exclusions, "Strategy metadata must exclude observed execution fields"
    excluded = {
        value.value
        for exclusion in exclusions
        for value in exclusion.elts
        if isinstance(value, ast.Constant)
    }
    assert {"actual_provider", "actual_model", "response_source"}.issubset(excluded)




def test_both_chat_transports_use_canonical_reasoning_authorization() -> None:
    """Inspect the actual selectors without importing the heavier chat runtime."""
    import ast

    tree = ast.parse(_chat_runtime_source())
    runtime = next(
        cls for cls in tree.body
        if isinstance(cls, ast.ClassDef) and cls.name == "ChatRuntime"
    )
    methods = {
        method.name: method
        for method in runtime.body
        if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    for method in (methods["execute"], methods["execute_stream"]):
        authorized_calls = [
            node for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_should_execute_authorized_reasoning"
        ]
        assert len(authorized_calls) == 1

    selector = methods["_should_execute_authorized_reasoning"]
    selector_source = ast.get_source_segment(_chat_runtime_source(), selector) or ""
    assert "plan.reasoning_modes" in selector_source
    assert "plan.topology" in selector_source
    assert "preferred_provider" not in selector_source
    assert "preferred_model" not in selector_source
