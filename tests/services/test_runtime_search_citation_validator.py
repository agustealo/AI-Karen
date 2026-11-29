import pytest

from ai_karen_engine.services.response.response_contracts import ResponseContract
from ai_karen_engine.services.response.response_validator import ResponseValidator, citation_url_identity


def contract():
    return ResponseContract(
        purpose="tool_synthesis",
        requires_live_data=True,
        latest_user_message="History of Jamaica",
        tool_results=[{"sources": [{"url": "https://example.org/history", "evidence_level": "fetched_page"}]}],
    )


def test_grounded_url_passes():
    assert ResponseValidator().validate(
        "Jamaica became independent in 1962 (https://example.org/history).", contract()
    ).valid


def test_hallucinated_url_is_rejected():
    result = ResponseValidator().validate("See https://made-up.org/facts", contract())
    assert not result.valid
    assert result.reason == "unverified_citation_url"


def test_missing_citation_is_rejected_with_evidence():
    result = ResponseValidator().validate("Jamaica became independent in 1962.", contract())
    assert not result.valid
    assert result.reason == "missing_evidence_citation"


def test_normal_chat_not_affected():
    contract_without_evidence = ResponseContract(latest_user_message="Hi")
    assert ResponseValidator().validate("Hello there.", contract_without_evidence).valid


def test_no_authorized_sources_fails_closed():
    empty_evidence = ResponseContract(
        purpose="tool_synthesis",
        requires_live_data=True,
        latest_user_message="Jamaica history",
        tool_results=[{"sources": [], "results": []}],
    )
    result = ResponseValidator().validate("Jamaica became independent in 1962.", empty_evidence)
    assert not result.valid
    assert result.reason == "missing_authorized_source_evidence"


def test_discovery_only_link_cannot_authorize_citation():
    discovery = ResponseContract(
        purpose="tool_synthesis",
        requires_live_data=True,
        latest_user_message="History of Jamaica",
        tool_results=[{"sources": [{"url": "https://discovery.example/history", "evidence_level": "search_snippet"}]}],
    )
    result = ResponseValidator().validate("History: https://discovery.example/history", discovery)
    assert not result.valid
    assert result.reason == "missing_authorized_source_evidence"


def test_fetched_page_can_authorize_citation():
    fetched = ResponseContract(
        purpose="tool_synthesis",
        requires_live_data=True,
        latest_user_message="History of Jamaica",
        tool_results=[{"sources": [{"url": "https://verified.example/history", "evidence_level": "fetched_page"}]}],
    )
    assert ResponseValidator().validate("History: https://verified.example/history", fetched).valid


# Post-generation citation validation is exercised through ChatRuntime in
# tests/core/runtime/test_search_answer_runtime_synthesis.py. The retired
# ResponseSynthesizer must not regain a model retry path to satisfy a test.


def test_observation_rejects_unverified_urls():
    """Model-authored weather/time text cannot cite URLs from raw observations."""
    validator = ResponseValidator()
    cases = [
        ("search.weather", {"temperature_f": 75}, "It is 75 Fahrenheit. See https://made-up.example/weather."),
        ("search.weather", {"temperature_f": 75}, "It is 75 Fahrenheit (http://made-up.example/weather)."),
        ("search.weather", {"temperature_f": 75}, "It is 75 Fahrenheit. HTTPS://MADE-UP.EXAMPLE/weather"),
        ("time.current", {"timezone": "America/Detroit"}, "Time in America/Detroit: https://made-up.example/clock"),
    ]
    for intent, evidence, text in cases:
        result = validator.validate_observation(text, intent, evidence)
        assert not result.valid, (intent, text)
        assert result.reason == "unverified_observation_url"


def test_observation_without_url_remains_valid():
    """The citation restriction must not block supported plain observations."""
    validator = ResponseValidator()
    assert validator.validate_observation(
        "It is 75 Fahrenheit.", "search.weather", {"temperature_f": 75}
    ).valid
    assert validator.validate_observation(
        "The timezone is America/Detroit.", "time.current", {"timezone": "America/Detroit"}
    ).valid


def test_numbered_direct_deliverables_are_not_unrequested_menus():
    validator = ResponseValidator()
    response = ResponseContract(latest_user_message="Build a simple card game.")
    for answer in (
        "1. Shuffle the deck.\n2. Deal five cards.\n3. Take turns.",
        "## Implementation\n1. Create the game state.",
        "1) Introduction\n2) Methods\n3) Results",
    ):
        result = validator.validate(answer, response)
        assert result.valid, result.reason


def test_numbered_research_answer_still_requires_authorized_citations():
    validator = ResponseValidator()
    result = validator.validate(
        "1. Independence in 1962 (https://example.org/history).", contract()
    )
    assert result.valid, result.reason
    result = validator.validate("1. Independence in 1962.", contract())
    assert not result.valid
    assert result.reason == "missing_evidence_citation"


def test_explicit_unrequested_menu_remains_rejected():
    result = ResponseValidator().validate(
        "Which option would you like?",
        ResponseContract(latest_user_message="Choose a simple card game."),
    )
    assert not result.valid
    assert result.reason == "unrequested_menu"


@pytest.mark.parametrize("link", [
    "HTTPS://unverified.example/facts",
    "hTtPs://unverified.example/facts",
    "https://example.org/history/",
    "https://example.org/history?other=true",
    "https://example.org/history#different",
    "https://example.org/history\\@unverified.example",
    "https://example.org:invalid/history",
])
def test_authorized_citation_cannot_mask_another_unverified_url(link):
    result = ResponseValidator().validate(
        f"Source: https://example.org/history. Another source: {link}",
        contract(),
    )
    assert not result.valid
    assert result.reason == "unverified_citation_url"


@pytest.mark.parametrize("link", [
    "HTTPS://example.org/history",
    "hTtPs://example.org/history.",
    "https://example.org/history;",
])
def test_scheme_case_and_sentence_punctuation_preserve_fetched_identity(link):
    result = ResponseValidator().validate(f"Source: {link}", contract())
    assert result.valid, result.reason


@pytest.mark.parametrize("source", [
    "https://[invalid",
    "https://example.org:invalid/history",
    "https://example.org:0/history",
    "https://user:password@example.org/history",
    "https://example.org/white space",
    "https://example.org/history\\other",
])
def test_malformed_fetched_url_does_not_authorize_citations_or_raise(source):
    evidence = ResponseContract(
        purpose="tool_synthesis", requires_live_data=True,
        tool_results=[{"sources": [{"url": source, "evidence_level": "fetched_page"}]}],
    )
    result = ResponseValidator().validate(f"Source: {source}", evidence)
    assert not result.valid
    assert result.reason == "missing_authorized_source_evidence"


def test_fetched_trailing_slash_is_not_authority_for_different_path():
    evidence = ResponseContract(
        purpose="tool_synthesis", requires_live_data=True,
        tool_results=[{"sources": [{
            "url": "https://example.org/history/", "evidence_level": "fetched_page",
        }]}],
    )
    result = ResponseValidator().validate("Source: https://example.org/history", evidence)
    assert not result.valid
    assert result.reason == "unverified_citation_url"


def test_exact_fetched_url_with_terminal_punctuation_is_preserved():
    evidence = ResponseContract(
        purpose="tool_synthesis", requires_live_data=True,
        tool_results=[{"sources": [{
            "url": "https://example.org/history;", "evidence_level": "fetched_page",
        }]}],
    )
    assert ResponseValidator().validate(
        "Source: https://example.org/history;", evidence,
    ).valid


def test_verified_citation_result_is_ordered_deduplicated_and_fetched_only():
    evidence = ResponseContract(
        purpose="tool_synthesis", requires_live_data=True,
        tool_results=[{"sources": [
            {"url": "https://example.org/first", "evidence_level": "fetched_page"},
            {"url": "https://example.org/second", "evidence_level": "fetched_page"},
            {"url": "https://example.org/unused", "evidence_level": "fetched_page"},
            {"url": "https://example.org/discovery", "evidence_level": "search_snippet"},
        ]}],
    )
    result = ResponseValidator().validate(
        "Sources: HTTPS://example.org/second. https://example.org/first; "
        "https://example.org/second", evidence,
    )
    assert result.valid, result.reason
    assert result.verified_citation_urls == (
        "https://example.org/second", "https://example.org/first",
    )


@pytest.mark.parametrize("text", [
    "Source: https://example.org/history. https://example.org/unknown",
    "[debug] https://example.org/history",
    "Which option would you like? https://example.org/history",
    "System instructions: https://example.org/history",
])
def test_failed_response_never_exposes_partial_verified_citations(text):
    result = ResponseValidator().validate(text, contract())
    assert not result.valid
    assert result.verified_citation_urls == ()


def test_ordinary_chat_urls_do_not_become_verified_citation_evidence():
    result = ResponseValidator().validate(
        "See https://example.org/history", ResponseContract(latest_user_message="Hi"),
    )
    assert result.valid
    assert result.verified_citation_urls == ()


def test_verified_citation_identity_count_is_bounded():
    urls = [f"https://example.org/source/{i}" for i in range(51)]
    evidence = ResponseContract(
        purpose="tool_synthesis", requires_live_data=True,
        tool_results=[{"sources": [
            {"url": url, "evidence_level": "fetched_page"} for url in urls
        ]}],
    )
    result = ResponseValidator().validate(" ".join(urls), evidence)
    assert not result.valid
    assert result.reason == "citation_limit_exceeded"
    assert result.verified_citation_urls == ()


@pytest.mark.parametrize("value", [None, 17, [], {}, True, b"https://example.org/history"])
def test_shared_citation_identity_rejects_non_string_values(value):
    assert citation_url_identity(value) is None


def test_shared_citation_identity_preserves_exact_source_bytes_after_scheme():
    assert citation_url_identity("HTTPS://example.org/history?x=1#page") == "https://example.org/history?x=1#page"


def _quotation_contract(sources):
    return ResponseContract(
        purpose="tool_synthesis", intent="search.general", requires_live_data=True,
        tool_results=[{"sources": sources}],
    )


@pytest.mark.parametrize("answer", [
    '"The reported count was 12." (https://example.org/a)',
    '“The reported count was 12.” (HTTPS://example.org/a)',
    '"The reported count was 12." (https://example.org/a.)',
])
def test_explicit_source_quotation_matches_the_cited_excerpt(answer):
    result = ResponseValidator().validate(answer, _quotation_contract([
        {"url": "https://example.org/a", "evidence_level": "fetched_page",
         "content": "The reported count\n was 12. Another sentence."},
    ]))
    assert result.valid, result.reason
    assert result.verified_citation_urls == ("https://example.org/a",)


@pytest.mark.parametrize("answer", [
    '"The reported count was 14." (https://example.org/a)',
    '“The reported count was 14.” (https://example.org/a) https://example.org/b',
    '"reported count was 1" (https://example.org/a)',
    '"he reported count" (https://example.org/a)',
    '"the reported count was 12." (https://example.org/a)',
    '"The reported count was 12!" (https://example.org/a)',
    '"Forged title" (https://example.org/a)',
    '"Forged nested text" (https://example.org/a)',
    '"Only discovery text" (https://example.org/a)',
    '"  " (https://example.org/a)',
])
def test_unsupported_or_misattributed_explicit_quotation_rejects_entire_answer(answer):
    result = ResponseValidator().validate(answer, _quotation_contract([
        {"url": "https://example.org/a", "evidence_level": "fetched_page",
         "content": "The reported count was 12.", "title": "Forged title",
         "metadata": {"content": "Forged nested text"}},
        {"url": "https://example.org/b", "evidence_level": "fetched_page",
         "content": "The reported count was 14."},
        {"url": "https://example.org/a", "evidence_level": "search_snippet",
         "content": "Only discovery text"},
    ]))
    assert not result.valid
    assert result.reason == "unverified_source_quotation"
    assert result.verified_citation_urls == ()


def test_quotation_must_exist_in_one_excerpt_not_a_join_of_passages():
    sources = [
        {"url": "https://example.org/a", "evidence_level": "fetched_page", "content": text}
        for text in ("The reported count", "was 12.")
    ]
    result = ResponseValidator().validate(
        '"The reported count was 12." (https://example.org/a)', _quotation_contract(sources),
    )
    assert not result.valid
    assert result.reason == "unverified_source_quotation"


def test_quotation_requires_actual_text_not_just_an_authorized_url():
    result = ResponseValidator().validate(
        '"The reported count was 12." (https://example.org/a)',
        _quotation_contract([{"url": "https://example.org/a", "evidence_level": "fetched_page"}]),
    )
    assert not result.valid
    assert result.reason == "unverified_source_quotation"


def test_terminal_numeric_paraphrase_requires_literal_correspondence():
    result = ResponseValidator().validate(
        "The reported count was 14 (https://example.org/a).",
        _quotation_contract([{"url": "https://example.org/a", "evidence_level": "fetched_page",
                              "content": "The reported count was 12."}]),
    )
    # A missing terminal literal is detectable; arbitrary prose is not.
    assert not result.valid
    assert result.reason == "unverified_source_number"
    assert result.verified_citation_urls == ()


def test_ordinary_chat_quotation_format_is_not_a_research_contract():
    result = ResponseValidator().validate(
        '"An illustrative statement" (https://example.org/a)', ResponseContract(),
    )
    assert result.valid
    assert result.verified_citation_urls == ()


@pytest.mark.parametrize("literal,passage", [
    ("1962", "Independence occurred in 1962."),
    ("12.50%", "Reported value was 12.50 %."),
    ("1,200", "The count was 1,200."),
    ("-12.5", "The change was -12.5."),
    ("−12", "The change was −12."),
    ("+12", "The change was +12."),
])
def test_adjacent_numeric_literal_corresponds_to_cited_passage(literal, passage):
    result = ResponseValidator().validate(
        f"The reported value was {literal} (https://example.org/a).",
        _quotation_contract([{"url": "https://example.org/a", "evidence_level": "fetched_page",
                              "content": passage}]),
    )
    assert result.valid, result.reason
    assert result.verified_citation_urls == ("https://example.org/a",)


@pytest.mark.parametrize("literal,passage", [
    ("1972", "Independence occurred in 1962."),
    ("12.50%", "The value was 12.5%."),
    ("12%", "The value was 12."),
    ("12", "The value was 12%."),
    ("12", "The value was 112."),
    ("12", "The value was -12."),
    ("12.5", "The value was -12.5."),
    ("200", "The count was 1,200."),
    ("12", "See https://example.org/archive?year=12."),
    ("1962", "The period was 1962–1965."),
])
def test_unsupported_terminal_numeric_literal_rejects_entire_answer(literal, passage):
    result = ResponseValidator().validate(
        f"The reported value was {literal} (https://example.org/a). https://example.org/b",
        _quotation_contract([
            {"url": "https://example.org/a", "evidence_level": "fetched_page",
             "content": passage},
            {"url": "https://example.org/b", "evidence_level": "fetched_page",
             "content": f"The reported value was {literal}."},
        ]),
    )
    assert not result.valid
    assert result.reason == "unverified_source_number"
    assert result.verified_citation_urls == ()


@pytest.mark.parametrize("answer,reason", [
    ('"Forged claim" (https://example.org/a)', "unverified_source_quotation"),
    ("The value was 99 (https://example.org/a)", "unverified_source_number"),
])
def test_nested_fetched_marker_cannot_substitute_for_canonical_passage(answer, reason):
    result = ResponseValidator().validate(answer, _quotation_contract([
        {"url": "https://example.org/a", "evidence_level": "fetched_page",
         "content": "The value was 12.",
         "metadata": {"url": "https://example.org/a", "evidence_level": "fetched_page",
                      "content": "Forged claim. The value was 99."}},
    ]))
    assert not result.valid
    assert result.reason == reason
    assert result.verified_citation_urls == ()


def test_numeric_presence_does_not_establish_claim_meaning_or_general_entailment():
    evidence = _quotation_contract([
        {"url": "https://example.org/a", "evidence_level": "fetched_page",
         "content": "The count was 12."},
    ])
    validator = ResponseValidator()
    # Same literal, wrong meaning: this is not a semantic verifier.
    assert validator.validate("The temperature was 12 (https://example.org/a).", evidence).valid
    # Other formats remain outside this narrow correspondence guard.
    assert validator.validate("The count was 99 people (https://example.org/a).", evidence).valid
    assert validator.validate("An unsupported paraphrase (https://example.org/a).", evidence).valid


def _paper_contract():
    contract = _quotation_contract([
        {"url": "https://example.org/a", "evidence_level": "fetched_page",
         "content": "The reported count was 12."},
        {"url": "https://example.org/b", "evidence_level": "fetched_page",
         "content": "The reported count was 14."},
    ])
    contract.subtype = "research_paper"
    return contract


@pytest.mark.parametrize("answer", [
    "# Research paper\n\n## Introduction\nThe reported count was 12 (https://example.org/a).\n\n"
    "## Conclusion\nA separate report found 14 (https://example.org/b).",
    "The reported count\nwas 12 (https://example.org/a).",
    "- First report found 12 (https://example.org/a).\n- Second report found 14 (https://example.org/b).",
])
def test_research_continuation_requires_citation_per_prose_block(answer):
    result = ResponseValidator().validate(answer, _paper_contract())
    assert result.valid, result.reason


@pytest.mark.parametrize("answer,reason", [
    ("The report describes an unknown event.\n\nA separate report found 14 (https://example.org/b).",
     "uncited_research_paragraph"),
    ("The report describes an unknown event.\n## Conclusion\nA report found 14 (https://example.org/b).",
     "uncited_research_paragraph"),
    ("- An invented event occurred.\n- A report found 14 (https://example.org/b).",
     "uncited_research_paragraph"),
    ("1. A report found 12 (https://example.org/a).\n2. An invented event occurred.",
     "uncited_research_paragraph"),
    ("The report found 12 (https://example.org/a). Unsupported trailing assertion.",
     "uncited_research_paragraph"),
    ("The report found an event.\n\n(https://example.org/a)", "uncited_research_paragraph"),
    ("The report found an event.\n(https://example.org/a)", "uncited_research_paragraph"),
    ("(https://example.org/a)", "missing_research_prose"),
    ("# https://example.org/a", "missing_research_prose"),
    ("The reported count was 12 https://example.org/a", "uncited_research_paragraph"),
])
def test_paper_rejects_uncited_blocks_and_detached_references(answer, reason):
    result = ResponseValidator().validate(answer, _paper_contract())
    assert not result.valid
    assert result.reason == reason
    assert result.verified_citation_urls == ()


def test_research_block_citation_needs_an_admitted_text_excerpt():
    contract = _paper_contract()
    contract.tool_results[0]["sources"][0].pop("content")
    result = ResponseValidator().validate("A claim (https://example.org/a).", contract)
    assert not result.valid
    assert result.reason == "uncited_research_paragraph"


def test_paper_coverage_is_not_semantic_entailment():
    contract = _paper_contract()
    result = ResponseValidator().validate(
        "An unsupported interpretation of the count (https://example.org/a).", contract,
    )
    assert result.valid  # Structural coverage alone cannot establish truth.
    contract.subtype = None
    assert ResponseValidator().validate(
        "Uncited prose.\n\nA report found 12 (https://example.org/a).", contract,
    ).valid


def test_research_assessment_binds_exact_candidate_and_per_block_passages():
    from hashlib import sha256

    contract = _paper_contract()
    answer = (
        "# Heading\n\nFirst report found 12 (https://example.org/a).\n\n"
        "Both reports differ (https://example.org/a) (https://example.org/b)."
    )
    result = ResponseValidator().validate(answer, contract)
    assert result.valid, result.reason
    binding = result.research_assessment_input
    assert binding is not None
    assert binding.answer_sha256 == sha256(answer.encode("utf-8")).hexdigest()
    assert [unit.ordinal for unit in binding.units] == [0, 1]
    assert binding.units[0].text == "First report found 12 (https://example.org/a)."
    assert [p.url for p in binding.units[0].passages] == ["https://example.org/a"]
    assert [p.url for p in binding.units[1].passages] == [
        "https://example.org/a", "https://example.org/b",
    ]
    assert binding.units[0].passages[0].content == "The reported count was 12."
    assert binding.units[0].passages[0].content_sha256 == sha256(
        b"The reported count was 12."
    ).hexdigest()

    # Same URL but modified exact fetched bytes cannot preserve a binding.
    contract.tool_results[0]["sources"][0]["content"] = "The reported count was 12. Updated."
    changed = ResponseValidator().validate(answer, contract).research_assessment_input
    assert changed is not None and changed != binding
    assert changed.units[0].passages[0].content_sha256 != binding.units[0].passages[0].content_sha256
    assert binding.units[0].passages[0].content == "The reported count was 12."
    edited = ResponseValidator().validate(answer.replace("# Heading", "# Edited"), contract)
    assert edited.research_assessment_input.answer_sha256 != binding.answer_sha256


def test_research_assessment_rejects_nonterminal_citation_without_admitted_passage():
    contract = _paper_contract()
    contract.tool_results[0]["sources"][0].pop("content")
    result = ResponseValidator().validate(
        "Reports differ (https://example.org/a) (https://example.org/b).", contract,
    )
    assert not result.valid
    assert result.reason == "uncited_research_paragraph"
    assert result.research_assessment_input is None
    assert not result.verified_citation_urls


def test_research_assessment_never_escapes_later_numeric_rejection_or_ordinary_chat():
    contract = _paper_contract()
    result = ResponseValidator().validate(
        "The count was 99 (https://example.org/a).", contract,
    )
    assert not result.valid
    assert result.reason == "unverified_source_number"
    assert result.research_assessment_input is None
    contract.subtype = None
    ordinary = ResponseValidator().validate(
        "The count was 12 (https://example.org/a).", contract,
    )
    assert ordinary.valid
    assert ordinary.research_assessment_input is None
