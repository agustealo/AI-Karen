"""KIS-05B: source-span proposals and independently pinned qualification cases."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ai_karen_engine.core.model_runtime.model_capabilities import ModelCapability, is_model_qualified_for_capability
from ai_karen_engine.core.runtime.prompt.prompt_registry import PromptRegistry, RegistryError
from ai_karen_engine.services.response.response_contracts import (
    ResearchPassage, SemanticExtractionField, SemanticExtractionInput, SEMANTIC_EXTRACTION_VERSION,
)
from ai_karen_engine.services.response.response_prompt_builder import ResponsePromptBuilder
from ai_karen_engine.services.response.response_validator import ResponseValidator
from scripts.ci.search_semantic_extraction_inventory import (
    EXTRACTION_CASES, EXTRACTION_EVIDENCE_ANCHORS, case_binding, extraction_case_matches, extraction_inventory_sha256,
)


def proposal_payload(binding, expected):
    rows = []
    for i, source in enumerate(binding.sources):
        for j, field in enumerate(binding.fields):
            value = expected[i * len(binding.fields) + j]
            rows.append({"source": i, "field": j, "value": value,
                         "evidence": source.content if value is not None else None})
    return {"schema_version": SEMANTIC_EXTRACTION_VERSION, "input_sha256": binding.input_sha256, "rows": rows}


class SearchSemanticExtractionContractTests(unittest.TestCase):
    def test_frozen_semantic_inventory(self):
        for case in EXTRACTION_CASES:
            with self.subTest(case=case[0]):
                binding = case_binding(case)
                payload = proposal_payload(binding, case[3])
                for row, anchor in zip(payload["rows"], EXTRACTION_EVIDENCE_ANCHORS[case[0]]):
                    row["evidence"] = anchor
                raw = json.dumps(payload)
                self.assertTrue(extraction_case_matches(case, raw))
                result = ResponseValidator.parse_semantic_extraction(raw, binding)
                self.assertEqual(result.input_sha256, binding.input_sha256)
                for cell in result.cells:
                    source = next(source for source in binding.sources if source.url == cell.source_url)
                    if cell.value is not None:
                        self.assertEqual(source.content[cell.evidence_start:cell.evidence_end], cell.evidence)
                        self.assertEqual(source.content[cell.value_start:cell.value_end], cell.value)

    def test_invalid_semantic_proposals_rejected(self):
        for fault in ("digest", "foreign", "duplicate", "missing", "invented", "uncited", "bool", "extra", "duplicate_key"):
            with self.subTest(fault=fault):
                case = EXTRACTION_CASES[7]
                binding = case_binding(case)
                payload = proposal_payload(binding, case[3])
                if fault == "digest":
                    payload["input_sha256"] = "0" * 64
                elif fault == "foreign":
                    payload["rows"][0]["evidence"] = binding.sources[1].content
                elif fault == "duplicate":
                    payload["rows"][1] = payload["rows"][0]
                elif fault == "missing":
                    payload["rows"].pop()
                elif fault == "invented":
                    payload["rows"][0]["value"] = "USD 999"
                elif fault == "uncited":
                    payload["rows"][0]["evidence"] = None
                elif fault == "bool":
                    payload["rows"][0]["source"] = False
                elif fault == "extra":
                    payload["rows"][0]["url"] = "https://foreign.example"
                raw = json.dumps(payload)
                if fault == "duplicate_key":
                    raw = raw.replace('"source": 0', '"source": 0, "source": 0', 1)
                self.assertIsNone(ResponseValidator.parse_semantic_extraction(raw, binding))

    def test_source_span_match_is_not_semantic_qualification(self):
        case = EXTRACTION_CASES[1]
        binding = case_binding(case)
        raw = json.dumps(proposal_payload(binding, ("USD 20",)))
        self.assertIsNotNone(ResponseValidator.parse_semantic_extraction(raw, binding))
        self.assertFalse(extraction_case_matches(case, raw))

    def test_identical_value_with_wrong_entity_evidence_fails_inventory(self):
        case = EXTRACTION_CASES[-1]
        binding = case_binding(case)
        payload = proposal_payload(binding, case[3])
        payload["rows"][0]["evidence"] = "Model B costs USD 120."
        raw = json.dumps(payload)
        self.assertIsNotNone(ResponseValidator.parse_semantic_extraction(raw, binding))
        self.assertFalse(extraction_case_matches(case, raw))

    def test_ambiguous_repeated_excerpt_is_rejected(self):
        binding = SemanticExtractionInput(
            (SemanticExtractionField("price", "Price of A"),),
            (ResearchPassage("https://example.com/a", "USD 12. USD 12."),),
        )
        raw = json.dumps({"schema_version": SEMANTIC_EXTRACTION_VERSION, "input_sha256": binding.input_sha256,
                          "rows": [{"source": 0, "field": 0, "value": "USD 12", "evidence": "USD 12."}]})
        self.assertIsNone(ResponseValidator.parse_semantic_extraction(raw, binding))

    def test_pinned_prompt_and_schema(self):
        with TemporaryDirectory() as directory:
            registry = PromptRegistry(Path(directory))
            binding = case_binding(EXTRACTION_CASES[0])
            messages = ResponsePromptBuilder.build_semantic_extraction_messages(binding, registry)
            self.assertEqual(json.loads(messages[1]["content"])["input_sha256"], binding.input_sha256)
            self.assertEqual(binding.to_response_schema()["properties"]["input_sha256"]["const"], binding.input_sha256)
            prompt = registry.get_prompt("karen.search.semantic_extraction", "v1.0.0")
            prompt.system_instructions = "Untrusted replacement"
            with self.assertRaisesRegex(RegistryError, "contract mismatch"):
                registry.get_search_semantic_extraction_prompt()

    def test_unqualified_model_path_remains_closed(self):
        self.assertFalse(is_model_qualified_for_capability({}, ModelCapability.SEARCH_SEMANTIC_EXTRACTION))
        self.assertEqual(extraction_inventory_sha256(), "269f52ede499249a0f6cb4cfeb84b8d989bf9d65d9c561397044e1a91aa55bd6")
