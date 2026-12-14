from __future__ import annotations

from pathlib import Path

from ai_karen_engine.core.runtime.prompt.prompt_service import PromptRuntimeService


ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "ai_karen_engine"


def _text(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_runtime_context_mapping_preserves_domain_order_without_caps() -> None:
    service = PromptRuntimeService()
    request = service.build_request_from_runtime_context(
        messages=[{"role": "user", "content": "latest"}],
        request_context={
            "user_facts": [{"id": f"u{i}", "content": f"user-{i}"} for i in range(8)],
            "project_facts": [{"id": f"p{i}", "content": f"project-{i}"} for i in range(7)],
            "episodic_items": [{"id": f"e{i}", "content": f"episode-{i}"} for i in range(6)],
            "semantic_long_term_items": [{"id": f"s{i}", "content": f"semantic-{i}"} for i in range(6)],
            "recalled_items": [{"id": f"r{i}", "content": f"recalled-{i}"} for i in range(6)],
        },
        integrated_context={
            "memories": [{"id": f"m{i}", "content": f"memory-{i}"} for i in range(6)],
            "instructions": [{"content": "keep policy"}, {"content": "keep policy"}, {"content": "be concise"}],
        },
        token_budget="invalid-budget",
    )

    assert len(request.profile["user_facts"]) == 8
    assert len(request.profile["project_facts"]) == 7
    assert [item["id"] for item in request.memory_items] == [
        *(f"e{i}" for i in range(6)),
        *(f"s{i}" for i in range(6)),
        *(f"r{i}" for i in range(6)),
        *(f"m{i}" for i in range(6)),
    ]
    assert request.system_instructions == "keep policy\nbe concise"
    assert request.token_budget == 4096


def test_exact_duplicate_memory_is_removed_without_rescoring() -> None:
    service = PromptRuntimeService()
    duplicate = {"id": "same", "content": "same-content"}
    request = service.build_request_from_runtime_context(
        messages=[{"role": "user", "content": "latest"}],
        integrated_context={"memories": [duplicate, duplicate, {"id": "next", "content": "next"}]},
    )
    assert [item["id"] for item in request.memory_items] == ["same", "next"]


def test_shadow_structured_sections_are_retired() -> None:
    helpers = _text("src/ai_karen_engine/utils/chat_helpers.py")
    memory_fetch = _text("src/ai_karen_engine/core/langgraph_orchestrator/nodes/memory_fetch.py")
    orchestrator = _text("src/ai_karen_engine/core/langgraph_orchestrator/langgraph_orchestrator.py")
    assert "build_structured_context_sections" not in helpers
    assert "structured_sections" not in memory_fetch
    assert "build_structured_context_sections" not in orchestrator


def test_langgraph_delegates_canonical_prompt_and_provider_execution_to_runtime() -> None:
    synth = _text("src/ai_karen_engine/core/langgraph_orchestrator/nodes/response_synth.py")
    workflow_runtime = _text("src/ai_karen_engine/core/runtime/workflow_generation.py")
    gateway = _text("src/ai_karen_engine/core/expression/gateway.py")
    engine = _text("src/ai_karen_engine/core/expression/engines/openai_compatible_engine.py")
    router = _text("src/ai_karen_engine/core/model_runtime/routing/llm_router_service.py")

    assert "WorkflowGenerationRequest(" in synth
    assert "self._workflow_generation_runtime.execute(generation_request)" in synth
    assert "build_request_from_runtime_context" not in synth
    assert "get_prompt_runtime_service" in workflow_runtime
    assert "build_request_from_runtime_context" in workflow_runtime
    assert "assemble_prompt(prompt_request)" in workflow_runtime
    assert "messages=assembled.messages" in workflow_runtime
    assert "execution_admission=admission" in workflow_runtime
    assert "await gateway.generate(task)" in workflow_runtime
    assert "ProviderRuntime" not in workflow_runtime
    assert "execute_chat(" not in workflow_runtime
    assert "await engine.generate(task)" in gateway
    # Parse OpenAICompatibleEngine.generate structurally so multiline formatting
    # never breaks the contract while preserving strict pre-dispatch reservation order.
    import ast

    engine_tree = ast.parse(engine)
    engine_cls = next(
        node for node in engine_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "OpenAICompatibleEngine"
    )
    generate_fn = next(
        node for node in engine_cls.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "generate"
    )
    reserve_calls = [
        node for node in ast.walk(generate_fn)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and isinstance(node.value.func.value, ast.Name)
        and node.value.func.value.id == "admission"
        and node.value.func.attr == "reserve_transport"
        and len(node.value.args) >= 1
        and isinstance(node.value.args[0], ast.Name)
        and node.value.args[0].id == "endpoint"
        and any(kw.arg == "max_tokens" for kw in node.value.keywords)
    ]
    assert len(reserve_calls) == 1
    reserve_lineno = reserve_calls[0].lineno
    governed_deadlines = [
        node.lineno for node in ast.walk(generate_fn)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "admission"
        and node.func.attr == "admitted_execution_deadline"
    ]
    assert governed_deadlines and all(reserve_lineno < line for line in governed_deadlines)
    governed_dispatches = [
        node.lineno for node in ast.walk(generate_fn)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and (
            (isinstance(node.value.func, ast.Name) and node.value.func.id == "execute_provider_endpoint")
            or (isinstance(node.value.func, ast.Attribute) and node.value.func.attr == "_stream_text_transport")
        )
        and node.lineno > reserve_lineno
    ]
    assert governed_dispatches
    assert "await execute_provider_endpoint(" in engine

    # LLMRouter remains selection-only; governed workflow execution belongs
    # to the expression gateway and canonical endpoint transport.
    assert 'context.get("prompt_text")' not in router
    assert "process_chat_request" not in router
    assert "_invoke_provider_for_text" not in router
    assert "_build_provider_prompt" not in router
    assert "select_provider" in router


def test_file_context_is_separate_from_conversation_context() -> None:
    manager_path = ROOT / "src/ai_karen_engine/core/langgraph_orchestrator/context/context_manager.py"
    file_store = _text("src/ai_karen_engine/core/langgraph_orchestrator/context/file_context_store.py")
    uploader = _text("src/ai_karen_engine/core/langgraph_orchestrator/context/file_upload_service.py")
    assert not manager_path.exists()
    assert "class FileContextStore" in file_store
    assert "class ContextFile" in file_store
    assert "FileContextUpdateRequest" in uploader
    assert "FileFileContextUpdateRequest" not in uploader


def test_dead_prompt_registry_budget_authority_is_removed() -> None:
    registry = _text("src/ai_karen_engine/core/runtime/prompt/prompt_registry.py")
    assert "def enforce_token_budget" not in registry


def test_context_contract_surface_is_alias_only() -> None:
    assert not (ROOT / "tests/core/context/test_context_contracts.py").exists()
    contracts = _text("src/ai_karen_engine/core/context/contracts.py")
    assert "ContextScope = CognitiveScope" in contracts
    assert "class ContextScope" not in contracts
    assert "class ContextSnapshot" not in contracts
