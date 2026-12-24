"""Guard against automatic submission of untrusted research excerpts."""

from pathlib import Path


def test_search_source_chat_handoff_requires_explicit_user_submission():
    path = (
        Path(__file__).resolve().parents[2]
        / "src/ui_launchers/Karen-AI-Theme/src/plugin_repo/intelligent-search/components/Panels.tsx"
    )
    source = path.read_text(encoding="utf-8")
    handoff = source.split("const sendToChat =", 1)[1].split(
        "/**", 1
    )[0]

    assert "karen:inject-message" in handoff
    assert "role: 'user'" in handoff
    assert "autoSubmit: false" in handoff
    assert "autoSubmit: true" not in handoff
    # Canonical invariant: the handoff injects NO page text at all (the
    # runtime retrieves and verifies evidence itself), so there is no
    # untrusted excerpt to auto-submit. Assert the absence, not old copy.
    assert "No webpage text is injected" in handoff
    assert "item.snippet" not in handoff
    assert "item.content" not in handoff


def test_research_follow_up_handoff_never_auto_submits_or_injects_page_text():
    path = (
        Path(__file__).resolve().parents[2]
        / "src/ui_launchers/Karen-AI-Theme/src/plugin_repo/intelligent-search/services/researchFollowUp.ts"
    )
    source = path.read_text(encoding="utf-8")
    assert "karen:inject-message" in source
    assert "role: 'user'" in source
    assert "autoSubmit: false" in source
    assert "autoSubmit: true" not in source
    assert "no webpage text is injected" in source.lower()
    # The follow-up may carry only bounded source references, never excerpts.
    assert ".snippet" not in source
    assert ".content" not in source
    assert "readable_content" not in source


def test_research_lead_cannot_assert_authorized_article_access():
    path = (
        Path(__file__).resolve().parents[2]
        / "src/ui_launchers/Karen-AI-Theme/src/plugin_repo/intelligent-search/components/Panels.tsx"
    )
    source = path.read_text(encoding="utf-8")
    handoff = source.split("const sendToChat =", 1)[1].split("/**", 1)[0]
    assert "server-side user/tenant authorization" in handoff
    assert "item.article_id" in handoff
    assert "Reported evidence level:" in handoff
    assert "independently research this source" in handoff
