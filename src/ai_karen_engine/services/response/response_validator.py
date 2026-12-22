"""Generic response validator for LLM completions."""

import re
import json
from urllib.parse import urlsplit
import logging
from dataclasses import dataclass
from typing import Optional, List, Any, cast
from hashlib import sha256

from .response_contracts import (
    CompactPremiseAssessmentInput, CompactPremiseAssessmentObservation,
    PremiseAssessmentInput, PremiseAssessmentProposal, PremiseFormalizationProposal,
    PremiseFormalizationInspection,
    ResearchAssessmentInput, ResearchAssessmentLabel, ResearchAssessmentProposal,
    ResearchPassage, ResearchProseUnit, ResearchUnitJudgment,
    SemanticExtractionInput, SemanticExtractionCell, SemanticExtractionProposal,
    SEMANTIC_EXTRACTION_VERSION,
)

logger = logging.getLogger(__name__)

@dataclass(slots=True)
class ValidationResult:
    valid: bool
    reason: Optional[str] = None
    message: Optional[str] = None
    # Ordered, deduplicated fetched URL identities from an entirely valid
    # grounded answer; no claim-level entailment or current-access grant.
    verified_citation_urls: tuple[str, ...] = ()
    # In-process structural binding only; not a verified claim receipt.
    research_assessment_input: ResearchAssessmentInput | None = None

# Generic menu detection
MENU_LIKE_PATTERNS = [
    re.compile(r"what do you want to hear\??", re.IGNORECASE),
    re.compile(r"which (one|option) (do you want|would you like)", re.IGNORECASE),
]

# Generic debug/provider prefix detection
DEBUG_PREFIX_PATTERNS = [
    re.compile(r"^\s*\[[a-z0-9_.:-]+\]\s*", re.IGNORECASE),
    re.compile(r"^\s*\([a-z0-9_.:-]+\s+provider\)\s*", re.IGNORECASE),
]

# Match schemes case-insensitively: browsers accept uppercase HTTPS, so a
# lowercase-only scanner could miss a second, unauthorized link.
_HTTP_CITATION = re.compile(r"https?://[^\s)\]>]+", re.IGNORECASE)

# Narrow, explicit inline quotation followed by a bare parenthesized URL.
# This is not a general Markdown quotation parser or semantic verifier.
_ADJACENT_QUOTATION = re.compile(
    r'(?:"(?P<straight>[^"\r\n]+)"|“(?P<curly>[^”\r\n]+)”)[ \t]*'
    r'\((?P<url>https?://[^\s)\]>]+)\)',
    re.IGNORECASE,
)

# Exact signed integer/decimal/grouped-number or percentage literals. Exclude
# word, date-range, URL-path and numeric-fragment boundaries. This deliberately
# does not parse units, arithmetic, spelled-out numbers or date formats.
_NUMERIC_LITERAL = (
    r"(?<![\w.,+\-−–—/:])"
    r"[+\-−]?[0-9]+(?:[.,][0-9]+)*(?:[ \t]*%)?"
    r"(?![\w%+\-−–—/:]|[.,][0-9])"
)
_SOURCE_NUMBER = re.compile(_NUMERIC_LITERAL)
_ADJACENT_NUMBER = re.compile(
    rf"(?P<number>{_NUMERIC_LITERAL})[ \t]+\((?P<url>https?://[^\s)\]>]+)\)",
    re.IGNORECASE,
)


# A structural coverage gate, not a Markdown AST or entailment classifier.
_RESEARCH_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+\S")
_RESEARCH_LIST_ITEM = re.compile(r"^[ \t]*(?:[-+*]|\d+[.)])[ \t]+\S")
_RESEARCH_TERMINAL_CITATION = re.compile(
    r"\((?P<url>https?://[^\s)\]>]+)\)[.!?;]?[ \t]*$",
    re.IGNORECASE,
)


# Repeated citation-only lines must not retroactively license the preceding
# physical line. The single-terminal pattern alone misses (URL) (URL).
_RESEARCH_CITATION_ONLY_LINE = re.compile(
    r"(?:\(https?://[^\s)\]>]+\)[ \t]*[.!?;,]?[ \t]*)+",
    re.IGNORECASE,
)


def _research_prose_blocks(text: str) -> list[str]:
    """Split plain paragraphs and list items; permit wrapped prose lines."""
    blocks: list[str] = []
    current: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or _RESEARCH_HEADING.match(raw_line):
            if current:
                blocks.append(" ".join(current))
                current = []
            continue
        # A citation-only physical line cannot retroactively cover prose.
        if _RESEARCH_CITATION_ONLY_LINE.fullmatch(line):
            if current:
                blocks.append(" ".join(current))
                current = []
            blocks.append(line)
            continue
        if _RESEARCH_LIST_ITEM.match(raw_line) and current:
            blocks.append(" ".join(current))
            current = []
        current.append(line)
    if current:
        blocks.append(" ".join(current))
    return blocks


def citation_url_identity(value: Any) -> Optional[str]:
    """Return exact fetched URL identity, normalizing only scheme case.

    Do not collapse path slashes, query strings or fragments; those may
    identify different evidence. Reject ambiguous parser inputs rather than
    letting malformed tool data throw or silently change the destination.
    """
    if (
        not isinstance(value, str) or not value or len(value) > 2000
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 or ch == chr(92)
               for ch in value)
    ):
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.port == 0
        ):
            return None
    except ValueError:
        return None
    # Preserve every byte after the scheme, including an empty query or
    # fragment delimiter. Re-serializing the URL can discard delimiters.
    return parsed.scheme + value[value.index(":"):]


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_assessment_key")
        result[key] = value
    return result


@dataclass(frozen=True, slots=True)
class PremiseAssessmentInspection:
    """Bounded parser observation, not an admitted judgment or execution grant."""

    proposal: PremiseAssessmentProposal | None
    contract_status: str
    reported_label: ResearchAssessmentLabel | None = None


class ResponseValidator:
    """Validates LLM responses against generic quality and format contracts."""

    @staticmethod
    async def inspect_compact_premise_assessment(
        binding: CompactPremiseAssessmentInput, completion: Any, result: Any,
        *, context: Any, plan: Any, meter: Any,
    ) -> CompactPremiseAssessmentObservation | None:
        """Observe the distinct compact wire only after canonical consumption.

        This is not a v1 parser, execution grant, delivery verdict or semantic
        proof. The runtime must separately authorize any eventual caller.
        Never synthesize provider output or accept caller-supplied raw JSON.
        """
        from ai_karen_engine.core.expression.contracts import ExpressionResult
        from ai_karen_engine.core.model_runtime.governed_model_admission import GovernedToolModelAdmission
        from ai_karen_engine.core.model_runtime.provider_execution import StructuredTransportCompletion
        from .response_prompt_builder import ResponsePromptBuilder
        from jsonschema import Draft202012Validator

        if (
            type(binding) is not CompactPremiseAssessmentInput
            or type(completion) is not StructuredTransportCompletion
            or type(result) is not ExpressionResult
        ):
            return None
        admission = completion.admission
        if (
            type(admission) is not GovernedToolModelAdmission
            or admission.authenticated_context is not context
            or admission.plan is not plan or admission.meter is not meter
            or completion.task_id != f"premise_assessment_compact_v2_{admission.correlation_id}"
            or not admission.verifies_consumed_structured_completion(completion, result)
            or not await meter.check_duration()
            or not admission.verifies_consumed_structured_completion(completion, result)
        ):
            return None
        try:
            if (
                completion.task.messages != ResponsePromptBuilder.build_compact_premise_assessment_messages(binding)
                or completion.task.response_schema != binding.to_response_schema()
                or type(result.text) is not str or not result.text or len(result.text) > 65536
            ):
                return None
            payload = json.loads(result.text, object_pairs_hook=_unique_json_object)
            if (
                type(payload) is not dict or set(payload) != {"label", "evidence_ordinals"}
                or type(payload["label"]) is not str
                or type(payload["evidence_ordinals"]) is not list
                or len(payload["evidence_ordinals"]) != 1
                or type(payload["evidence_ordinals"][0]) is not int
                or payload["evidence_ordinals"][0] != 0
                or not Draft202012Validator(binding.to_response_schema()).is_valid(payload)
            ):
                return None
            return CompactPremiseAssessmentObservation(
                input_sha256=binding.assessment.input_sha256,
                label=cast(ResearchAssessmentLabel, payload["label"]),
                evidence_refs=((0, sha256(binding.assessment.premises[0].encode("utf-8")).hexdigest()),),
            )
        except (ValueError, TypeError, RecursionError, UnicodeError):
            return None

    @staticmethod
    def parse_premise_formalization(
        raw: str, binding: PremiseAssessmentInput,
    ) -> PremiseFormalizationProposal | None:
        """Compatibility projection: only admitted conditional proposals."""
        return ResponseValidator.inspect_premise_formalization(raw, binding).proposal

    @staticmethod
    def inspect_premise_formalization(
        raw: str, binding: PremiseAssessmentInput,
    ) -> PremiseFormalizationInspection:
        """Validate a proposed formalization without admitting a judgment.

        Every original source item must have a matching ordinal and hash.
        The model may split one source into several formal statements, but
        may not add source rows, omit them, or claim semantic verification.
        Only the canonical BeliefEngine evaluates the formal representation.
        No model execution, persistence, authorization or prose reconciliation
        is performed by this method.
        """
        if (
            type(raw) is not str or not raw or len(raw) > 65536
            or type(binding) is not PremiseAssessmentInput
            or not binding.supports_formalization()
        ):
            return PremiseFormalizationInspection("rejected")
        try:
            payload = json.loads(raw, object_pairs_hook=_unique_json_object)
            digest = binding.input_sha256
            if (
                type(payload) is not dict
                or set(payload) != {"schema_version", "input_sha256", "premises", "candidate"}
                or payload["schema_version"] != "premise_formalization_v1"
                or payload["input_sha256"] != digest
                or type(payload["premises"]) is not list
                or len(payload["premises"]) != len(binding.premises)
                or (
                    payload["candidate"] is not None
                    and (type(payload["candidate"]) is not str or len(payload["candidate"]) > 256)
                )
            ):
                return PremiseFormalizationInspection("rejected")
            # The portable schema is a wire constraint, never sufficient
            # admission. Full ordered coverage and aggregate bounds follow.
            from jsonschema import Draft202012Validator

            if not Draft202012Validator(binding.to_formalization_schema()).is_valid(payload):
                return PremiseFormalizationInspection("rejected")
            abstaining = payload["candidate"] is None
            groups: list[tuple[str, ...]] = []
            flat: list[str] = []
            source_ordinals: list[int] = []
            for ordinal, row in enumerate(payload["premises"]):
                if (
                    type(row) is not dict
                    or set(row) != {"ordinal", "content_sha256", "statements"}
                    or type(row["ordinal"]) is not int
                    or row["ordinal"] != ordinal
                    or row["content_sha256"] != sha256(
                        binding.premises[ordinal].encode("utf-8"),
                    ).hexdigest()
                    or type(row["statements"]) is not list
                    or (not row["statements"]) != abstaining
                    or len(flat) + len(row["statements"]) > 128
                    or any(type(s) is not str or len(s) > 256 for s in row["statements"])
                ):
                    return PremiseFormalizationInspection("rejected")
                group = tuple(row["statements"])
                groups.append(group)
                flat.extend(group)
                source_ordinals.extend([ordinal] * len(group))
        except (ValueError, TypeError, RecursionError, UnicodeError):
            return PremiseFormalizationInspection("rejected")

        if abstaining:
            # Exact ordered source coverage and empty groups were verified above.
            return PremiseFormalizationInspection("abstained")

        from ai_karen_engine.core.reasoning.belief.assessment import BeliefEngine

        derivation = BeliefEngine().assess_explicit_formal_source(
            tuple(flat), payload["candidate"],
        )
        if derivation is None:
            return PremiseFormalizationInspection("rejected")
        proposal = PremiseFormalizationProposal(
            input_sha256=digest,
            premise_statements=tuple(groups),
            candidate_statement=payload["candidate"],
            conditional_derivation=derivation,
            conditional_source_ordinals=tuple(sorted({
                source_ordinals[i] for i in derivation.premise_ordinals
            })),
        )
        return PremiseFormalizationInspection("proposed", proposal)

    @staticmethod
    def parse_premise_assessment(
        raw: str, binding: PremiseAssessmentInput,
    ) -> PremiseAssessmentProposal | None:
        """Compatibility parser; governed wire assessment also checks its schema."""
        return ResponseValidator.inspect_premise_assessment(
            raw, binding, require_wire_schema=False,
        ).proposal

    @staticmethod
    def inspect_premise_assessment(
        raw: str, binding: PremiseAssessmentInput, *, require_wire_schema: bool = True,
    ) -> PremiseAssessmentInspection:
        """Classify structural rejection without exposing private provider output."""
        if (
            type(raw) is not str or not raw or len(raw) > 65536
            or type(binding) is not PremiseAssessmentInput
        ):
            logger.warning("premise_assessment_rejected:invalid_input")
            return PremiseAssessmentInspection(None, "invalid_input")
        try:
            payload = json.loads(raw, object_pairs_hook=_unique_json_object)
            digest = binding.input_sha256
        except (ValueError, TypeError, RecursionError):
            logger.warning("premise_assessment_rejected:invalid_json_or_binding")
            return PremiseAssessmentInspection(None, "invalid_json_or_binding")
        if type(payload) is not dict:
            logger.warning("premise_assessment_rejected:root_not_object")
            return PremiseAssessmentInspection(None, "root_not_object")
        expected_keys = {"schema_version", "input_sha256", "label", "evidence_refs"}
        observed_keys = set(payload)
        if observed_keys != expected_keys:
            # Counts and known property names only. Unknown keys may contain
            # private data or injected log text and must never be emitted.
            logger.warning(
                "premise_assessment_rejected:property_set_mismatch "
                "missing=%s unexpected_count=%d",
                ",".join(sorted(expected_keys - observed_keys)),
                len(observed_keys - expected_keys),
            )
            return PremiseAssessmentInspection(None, "property_set_mismatch")
        if payload["schema_version"] != "premise_assessment_v1":
            logger.warning("premise_assessment_rejected:schema_version_mismatch")
            return PremiseAssessmentInspection(None, "schema_version_mismatch")
        if payload["input_sha256"] != digest:
            logger.warning("premise_assessment_rejected:input_digest_mismatch")
            return PremiseAssessmentInspection(None, "input_digest_mismatch")
        if (
            type(payload["label"]) is not str
            or payload["label"] not in {"supported", "contradicted", "insufficient_evidence"}
        ):
            logger.warning("premise_assessment_rejected:invalid_label")
            return PremiseAssessmentInspection(None, "invalid_label")
        # Only an allowlisted label on an exact-input-bound envelope is
        # reportable. It never becomes a proposal until all checks succeed.
        reported = cast(ResearchAssessmentLabel, payload["label"])
        if (
            type(payload["evidence_refs"]) is not list
            or len(payload["evidence_refs"]) > len(binding.premises)
        ):
            logger.warning("premise_assessment_rejected:invalid_reference_collection")
            return PremiseAssessmentInspection(None, "invalid_reference_collection", reported)
        refs: list[tuple[int, str]] = []
        for ref in payload["evidence_refs"]:
            if (
                type(ref) is not dict
                or set(ref) != {"ordinal", "content_sha256"}
                or type(ref["ordinal"]) is not int
                or not 0 <= ref["ordinal"] < len(binding.premises)
                or type(ref["content_sha256"]) is not str
            ):
                logger.warning("premise_assessment_rejected:invalid_reference_identity")
                return PremiseAssessmentInspection(None, "invalid_reference_identity", reported)
            ordinal = ref["ordinal"]
            expected = sha256(binding.premises[ordinal].encode("utf-8")).hexdigest()
            identity = (ordinal, expected)
            if ref["content_sha256"] != expected:
                logger.warning("premise_assessment_rejected:reference_digest_mismatch")
                return PremiseAssessmentInspection(None, "reference_digest_mismatch", reported)
            if identity in refs:
                logger.warning("premise_assessment_rejected:duplicate_reference")
                return PremiseAssessmentInspection(None, "duplicate_reference", reported)
            refs.append(identity)
        if payload["label"] != "insufficient_evidence" and not refs:
            # Keep the existing fixed log contract. The bound inspection
            # carries the allowlisted label separately for CI diagnostics.
            logger.warning("premise_assessment_rejected:missing_required_evidence")
            return PremiseAssessmentInspection(None, "missing_required_evidence", reported)
        if require_wire_schema:
            from jsonschema import Draft202012Validator

            if not Draft202012Validator(binding.to_response_schema()).is_valid(payload):
                logger.warning("premise_assessment_rejected:wire_schema_mismatch")
                return PremiseAssessmentInspection(None, "wire_schema_mismatch", reported)
        return PremiseAssessmentInspection(
            PremiseAssessmentProposal(
                input_sha256=digest, label=reported, evidence_refs=tuple(refs),
            ),
            "valid", reported,
        )

    @staticmethod
    def parse_semantic_extraction(
        raw: str, binding: SemanticExtractionInput,
    ) -> SemanticExtractionProposal | None:
        """Validate complete source spans, never certify semantic correctness."""
        if (type(binding) is not SemanticExtractionInput or type(raw) is not str
                or not raw or len(raw) > 65536):
            return None
        try:
            # Reject mutated/forged input before checking its digest.
            binding.__post_init__()
            digest = binding.input_sha256
            payload = json.loads(raw, object_pairs_hook=_unique_json_object)
        except (ValueError, TypeError, RecursionError, UnicodeError, AttributeError):
            return None
        if (type(payload) is not dict or set(payload) != {"schema_version", "input_sha256", "rows"}
                or payload["schema_version"] != SEMANTIC_EXTRACTION_VERSION
                or payload["input_sha256"] != digest or type(payload["rows"]) is not list
                or len(payload["rows"]) != len(binding.sources) * len(binding.fields)):
            return None
        cells = []
        index = 0
        for source_id, source in enumerate(binding.sources):
            for field_id, requested in enumerate(binding.fields):
                row = payload["rows"][index]
                index += 1
                if (type(row) is not dict or set(row) != {"source", "field", "value", "evidence"}
                        or type(row["source"]) is not int or row["source"] != source_id
                        or type(row["field"]) is not int or row["field"] != field_id):
                    return None
                value, evidence = row["value"], row["evidence"]
                if value is None and evidence is None:
                    cells.append(SemanticExtractionCell(
                        source.url, source.content_sha256, requested.name, None, None,
                    ))
                    continue
                if (type(value) is not str or not value.strip() or len(value) > 256
                        or type(evidence) is not str or not evidence.strip() or len(evidence) > 512):
                    return None
                start = source.content.find(evidence)
                offset = evidence.find(value)
                # Include overlapping occurrences. Ambiguous evidence must abstain.
                if (start < 0 or source.content.find(evidence, start + 1) >= 0
                        or offset < 0 or evidence.find(value, offset + 1) >= 0):
                    return None
                end = start + len(evidence)
                value_start = start + offset
                cells.append(SemanticExtractionCell(
                    source.url, source.content_sha256, requested.name,
                    source.content[value_start:value_start + len(value)],
                    source.content[start:end], start, end,
                    value_start, value_start + len(value),
                ))
        return SemanticExtractionProposal(digest, tuple(cells))

    @staticmethod
    def parse_research_assessment(
        raw: str, binding: ResearchAssessmentInput,
    ) -> ResearchAssessmentProposal | None:
        """Admit only a complete, exact-input-bound judgment proposal.

        Structural validity is not semantic accuracy. The caller must
        separately establish execution authorization, observed model identity,
        and evaluator quality before using any proposal as evidence.
        """
        if (
            not isinstance(raw, str) or not raw or len(raw) > 65536
            or not isinstance(binding, ResearchAssessmentInput)
            or not binding.units
        ):
            return None
        # The binding is an internal data contract, not an authority grant.
        # Reject malformed units before hashing or trusting their references.
        if (
            type(binding.answer_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", binding.answer_sha256) is None
            or type(binding.units) is not tuple
        ):
            return None
        for ordinal, unit in enumerate(binding.units):
            if (
                type(unit) is not ResearchProseUnit
                or type(unit.ordinal) is not int
                or unit.ordinal != ordinal
                or type(unit.text) is not str
                or not unit.text.strip()
                or type(unit.passages) is not tuple
                or not unit.passages
            ):
                return None
            for passage in unit.passages:
                if (
                    type(passage) is not ResearchPassage
                    or type(passage.url) is not str
                    or citation_url_identity(passage.url) != passage.url
                    or type(passage.content) is not str
                    or not passage.content.strip()
                ):
                    return None
        try:
            payload = json.loads(raw, object_pairs_hook=_unique_json_object)
        except (ValueError, TypeError, RecursionError):
            return None
        if (
            type(payload) is not dict
            or set(payload) != {"schema_version", "input_sha256", "judgments"}
            or payload["schema_version"] != "research_assessment_v1"
            or payload["input_sha256"] != binding.input_sha256
            or type(payload["judgments"]) is not list
            or len(payload["judgments"]) != len(binding.units)
        ):
            return None
        judgments: list[ResearchUnitJudgment] = []
        for unit, row in zip(binding.units, payload["judgments"]):
            if (
                type(row) is not dict
                or set(row) != {"ordinal", "label", "evidence_refs"}
                or type(row["ordinal"]) is not int
                or row["ordinal"] != unit.ordinal
                or type(row["label"]) is not str
                or row["label"] not in {"supported", "contradicted", "insufficient_evidence"}
                or type(row["evidence_refs"]) is not list
            ):
                return None
            allowed = {(p.url, p.content_sha256) for p in unit.passages}
            refs: list[tuple[str, str]] = []
            if len(row["evidence_refs"]) > len(allowed):
                return None
            for ref in row["evidence_refs"]:
                if (
                    type(ref) is not dict or set(ref) != {"url", "content_sha256"}
                    or type(ref["url"]) is not str
                    or type(ref["content_sha256"]) is not str
                ):
                    return None
                identity = (ref["url"], ref["content_sha256"])
                if identity not in allowed or identity in refs:
                    return None
                refs.append(identity)
            if row["label"] != "insufficient_evidence" and not refs:
                return None
            judgments.append(ResearchUnitJudgment(
                ordinal=unit.ordinal, label=cast(ResearchAssessmentLabel, row["label"]),
                evidence_refs=tuple(refs),
            ))
        return ResearchAssessmentProposal(
            input_sha256=binding.input_sha256, judgments=tuple(judgments),
        )


    def validate(self, text: str, contract: Any) -> ValidationResult:
        """
        Validate response text against a ResponseContract.
        Args:
            text: Raw response from LLM.
            contract: ResponseContract instance defining requirements.
        """
        if not text or not text.strip():
            return ValidationResult(valid=False, reason="empty_response")

        verified_citations: dict[str, None] = {}
        research_assessment_input: ResearchAssessmentInput | None = None
        # Citation URLs must be backed by authorized tool evidence.
        if getattr(contract, "purpose", None) == "tool_synthesis" and getattr(contract, "requires_live_data", False):
            allowed: set[str] = set()
            check_correspondence = getattr(contract, "intent", None) == "search.general"
            passages: dict[str, list[ResearchPassage]] = {}
            tool_results = getattr(contract, "tool_results", [])
            if check_correspondence and isinstance(tool_results, list):
                # The runtime supplies a flat sources list of admitted excerpts.
                # Do not use arbitrary nested metadata as passage authority.
                for result in tool_results:
                    records = result.get("sources") if isinstance(result, dict) else None
                    if not isinstance(records, list):
                        continue
                    for record in records:
                        if not isinstance(record, dict) or record.get("evidence_level") != "fetched_page":
                            continue
                        identity = citation_url_identity(record.get("url"))
                        content = record.get("content")
                        if identity is not None and isinstance(content, str) and content.strip():
                            passages.setdefault(identity, []).append(ResearchPassage(identity, content))

            def collect(value: Any) -> None:
                if isinstance(value, dict):
                    # Discovery links are not fetched evidence and cannot
                    # authorize a citation to page content.
                    # Only verified fetched pages may authorize model citations.
                    # Other nested tool metadata is never a source of truth.
                    if value.get("evidence_level") != "fetched_page":
                        for key, item in value.items():
                            if key not in {"url", "canonical_url", "final_url"}:
                                collect(item)
                        return
                    for key, item in value.items():
                        if key in {"url", "canonical_url", "final_url"} and isinstance(item, str):
                            identity = citation_url_identity(item)
                            if identity is not None:
                                allowed.add(identity)
                        else:
                            collect(item)
                elif isinstance(value, list):
                    for item in value:
                        collect(item)
            collect(tool_results)
            if not allowed:
                return ValidationResult(valid=False, reason="missing_authorized_source_evidence")
            cited = _HTTP_CITATION.findall(text)
            if not cited:
                return ValidationResult(valid=False, reason="missing_evidence_citation")
            citation_identities: dict[str, str] = {}
            for url in cited:
                # Prefer the exact URL. Only sentence punctuation may be
                # removed, and only when the resulting URL is authorized.
                identity = citation_url_identity(url)
                if identity is None or identity not in allowed:
                    identity = citation_url_identity(url.rstrip(".,;"))
                if identity is None or identity not in allowed:
                    return ValidationResult(valid=False, reason="unverified_citation_url")
                verified_citations[identity] = None
                citation_identities[url] = identity
                if len(verified_citations) > 50:
                    return ValidationResult(valid=False, reason="citation_limit_exceeded")

            if getattr(contract, "requires_research_paragraph_citations", False) is True:
                blocks = _research_prose_blocks(text)
                if not blocks:
                    return ValidationResult(valid=False, reason="missing_research_prose")
                units: list[ResearchProseUnit] = []
                for ordinal, block in enumerate(blocks):
                    terminal = _RESEARCH_TERMINAL_CITATION.search(block)
                    if terminal is None:
                        return ValidationResult(valid=False, reason="uncited_research_paragraph")
                    identity = citation_identities.get(terminal["url"], "")
                    if not passages.get(identity):
                        return ValidationResult(valid=False, reason="uncited_research_paragraph")
                    # A detached link or citation-only block is not prose.
                    if not re.search(r"[^\W\d_]", _HTTP_CITATION.sub("", block[:terminal.start()])):
                        return ValidationResult(valid=False, reason="missing_research_prose")
                    # Bind every citation in this block, not the whole fetched
                    # corpus and not just the last URL. A nested URL marker
                    # without a direct admitted text excerpt is insufficient.
                    identities = dict.fromkeys(
                        citation_identities.get(url, "")
                        for url in _HTTP_CITATION.findall(block)
                    )
                    if any(not passages.get(ref) for ref in identities):
                        return ValidationResult(valid=False, reason="uncited_research_paragraph")
                    units.append(ResearchProseUnit(
                        ordinal=ordinal, text=block,
                        passages=tuple(dict.fromkeys(
                            passage for ref in identities for passage in passages[ref]
                        )),
                    ))
                research_assessment_input = ResearchAssessmentInput(
                    answer_sha256=sha256(text.encode("utf-8")).hexdigest(),
                    units=tuple(units),
                )

            if check_correspondence:
                for match in _ADJACENT_QUOTATION.finditer(text):
                    quote = " ".join((match["straight"] or match["curly"]).split())
                    # Whitespace may differ after extraction, but case, words,
                    # punctuation and token boundaries must remain intact.
                    # Never assemble a quotation across separate excerpts.
                    if not quote:
                        return ValidationResult(valid=False, reason="unverified_source_quotation")
                    pattern = re.escape(quote)
                    if re.match(r"\w", quote[0]):
                        pattern = r"(?<!\w)" + pattern
                    if re.match(r"\w", quote[-1]):
                        pattern += r"(?!\w)"
                    identity = citation_identities.get(match["url"], "")
                    if not any(
                        re.search(pattern, " ".join(passage.content.split()))
                        for passage in passages.get(identity, ())
                    ):
                        return ValidationResult(valid=False, reason="unverified_source_quotation")

                # Only inspect explicit terminal numeric literals directly
                # followed by a parenthesized source citation. Numeric presence
                # is necessary for this format, not proof of meaning or units.
                numeric_by_source: dict[str, set[str]] = {}
                for match in _ADJACENT_NUMBER.finditer(text):
                    identity = citation_identities.get(match["url"], "")
                    if identity not in numeric_by_source:
                        numeric_by_source[identity] = {
                            token.group().replace(" ", "").replace("\t", "")
                            for passage in passages.get(identity, ())
                            for token in _SOURCE_NUMBER.finditer(
                                _HTTP_CITATION.sub(" ", " ".join(passage.content.split()))
                            )
                        }
                    literal = match["number"].replace(" ", "").replace("\t", "")
                    if literal not in numeric_by_source[identity]:
                        return ValidationResult(valid=False, reason="unverified_source_number")

        # 1. Check for debug/provider prefixes
        if getattr(contract, "disallow_debug_prefixes", True):
            for pattern in DEBUG_PREFIX_PATTERNS:
                if pattern.search(text):
                    return ValidationResult(valid=False, reason="debug_prefix_detected")

        # 2. Check for unrequested menus in direct answer mode
        if getattr(contract, "response_mode", "direct_answer") == "direct_answer":
            if getattr(contract, "disallow_unrequested_menu", True):
                if self._looks_like_unrequested_menu(text):
                    return ValidationResult(valid=False, reason="unrequested_menu")

        # 3. Check for prompt echo/leaked instructions
        if getattr(contract, "disallow_prompt_echo", True):
            if self._looks_like_prompt_echo(text, contract):
                return ValidationResult(valid=False, reason="prompt_echo_detected")

        # No partial result escapes if any later response check fails.
        return ValidationResult(
            valid=True, verified_citation_urls=tuple(verified_citations),
            research_assessment_input=research_assessment_input,
        )

    def validate_observation(self, text: str, intent: str, evidence: dict[str, Any]) -> ValidationResult:
        """Conservative second gate for model-authored live observations.

        Reject unsupported facts rather than turning ambiguous generation into
        apparently verified weather or time. Numeric fidelity is necessary but
        is not a substitute for the structured evidence in the presentation.
        """
        if not evidence or intent not in {"search.weather", "time.current"}:
            return ValidationResult(valid=False, reason="missing_observation_evidence")
        # Do not surface policy and memory-routing terminology as an answer,
        # even when every factual number matches a verified observation.
        # Keep this refusal in the single response-validation owner. The
        # runtime falls back to the tool's actual observation without
        # attributing the rejected output to a model.
        if re.search(
            r"\b(?:time\.current|search\.weather|continuity\s+(?:primary\s+)?candidate|"
            r"recurring\s+behavioral\s+patterns|execution\s+policy\s+decision|"
            r"authorized\s+execution\s+plan|hidden\s+system\s+prompt)\b",
            text, re.IGNORECASE,
        ):
            return ValidationResult(
                valid=False, reason="internal_observation_metadata",
            )
        # Verified observations are not fetched pages and authorize no URL citations.
        if re.search(r"https?://[^\s)\]>]+", text, re.IGNORECASE):
            return ValidationResult(valid=False, reason="unverified_observation_url")
        number_pattern = r"(?<!\w)\d+(?:[.,]\d+)*(?!\w)"
        authorized = set(re.findall(number_pattern, " ".join(map(str, evidence.values()))))
        reported = set(re.findall(number_pattern, text))
        if not reported.issubset(authorized):
            return ValidationResult(valid=False, reason="unverified_observation_number")

        lowered = text.casefold()
        if intent == "search.weather":
            # Never let a current observation silently become a future forecast.
            forecast_words = r"\b(?:tomorrow|next week|next month|will rain|will snow|forecast)\b"
            if re.search(forecast_words, lowered) and not evidence.get("forecast"):
                return ValidationResult(valid=False, reason="unsupported_forecast")
            allowed_conditions = " ".join(
                str(evidence.get(k) or "") for k in ("condition", "conditions")
            ).casefold()
            condition_terms = (
                "sunny", "cloudy", "rainy", "raining", "snowy", "snowing",
                "stormy", "foggy", "clear", "overcast", "windy",
            )
            stated = {term for term in condition_terms if re.search(r"\b" + term + r"\b", lowered)}
            if stated and not all(term in allowed_conditions for term in stated):
                return ValidationResult(valid=False, reason="unsupported_weather_condition")
            # Explicit temperature-unit claims must be supported by the same
            # field or a declared unit. Do not infer units from country.
            unit = str(evidence.get("unit") or evidence.get("units") or "").casefold()
            celsius = bool(re.search(r"\b(?:celsius|degrees c|°c)\b", lowered))
            fahrenheit = bool(re.search(r"\b(?:fahrenheit|degrees f|°f)\b", lowered))
            if celsius and "temperature_c" not in evidence and unit not in {"c", "°c", "celsius"}:
                return ValidationResult(valid=False, reason="unsupported_temperature_unit")
            if fahrenheit and "temperature_f" not in evidence and unit not in {"f", "°f", "fahrenheit"}:
                return ValidationResult(valid=False, reason="unsupported_temperature_unit")
        else:
            zones = [
                str(evidence[k]).casefold() for k in ("timezone", "resolved_timezone")
                if evidence.get(k)
            ]
            claimed = re.findall(r"\b(?:America|Europe|Asia|Africa|Australia|Pacific)/[A-Za-z_]+\b", text)
            if any(zone.casefold() not in zones for zone in claimed):
                return ValidationResult(valid=False, reason="unsupported_timezone")
        return ValidationResult(valid=True)

    def _looks_like_unrequested_menu(self, text: str) -> bool:
        """Detect if text looks like a menu or a list of options."""
        # Numbered steps, outlines and research sections are valid direct
        # answers. Only explicit choice-seeking language is a menu signal.
        return any(pattern.search(text) for pattern in MENU_LIKE_PATTERNS)

    def _looks_like_prompt_echo(self, text: str, contract: Any) -> bool:
        """Detect if the LLM is just echoing the prompt or instructions."""
        normalized = text.lower()
        
        # Leaked instruction markers
        markers = [
            "latest user message:",
            "assistant context:",
            "system instructions:",
            "respond directly",
            "do not return a menu",
            "ready to help",
            "i'm ready to help",
        ]
        
        for marker in markers:
            if marker in normalized:
                return True
                
        # If it exactly matches the latest user message (echoing)
        user_msg = getattr(contract, "latest_user_message", "").lower()
        if user_msg and user_msg in normalized and len(normalized) < len(user_msg) + 20:
            return True
            
        return False
