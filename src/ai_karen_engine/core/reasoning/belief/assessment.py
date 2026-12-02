"""Belief assessment engine for AI-Karen reasoning.

Evaluates claims against evidence using pure cognitive logic only.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

from .contracts import (
    EVIDENCE_STRENGTH_WEIGHTS,
    SOURCE_CREDIBILITY,
    STALENESS_THRESHOLD_HOURS,
    BeliefAssessment,
    BeliefClaim,
    BeliefContradiction,
    BeliefVerdict,
    ClaimScope,
    ClaimStatus,
    ClaimTemporalValidity,
    ConfidenceMetrics,
    ContradictionKind,
    ContradictionNature,
    Evidence,
    EvidenceRelation,
    EvidenceStrength,
    EvidenceType,
    UncertaintySource,
    make_contradiction_id,
)

logger = logging.getLogger(__name__)


class BeliefEngine:
    """Assess belief claims using evidence and confidence dimensions."""

    def __init__(self, staleness_threshold_hours: float = STALENESS_THRESHOLD_HOURS) -> None:
        self._staleness_threshold_hours = staleness_threshold_hours

    def assess(self, claim: BeliefClaim, evidence: list[Evidence]) -> BeliefAssessment:
        metrics = ConfidenceMetrics()
        reason_codes: list[str] = []
        uncertainty_sources: list[UncertaintySource] = []
        evidence_refs = [item.evidence_id for item in evidence]

        metrics.source_confidence = SOURCE_CREDIBILITY.get(claim.source, 0.5)
        if claim.source == EvidenceType.SYSTEM_INFERENCE:
            uncertainty_sources.append(UncertaintySource.INFERENCE_ONLY)
        if claim.source == EvidenceType.MEMORY:
            uncertainty_sources.append(UncertaintySource.SINGLE_SOURCE)

        supporting = [
            item
            for item in evidence
            if item.relation in (EvidenceRelation.SUPPORTS, EvidenceRelation.CORROBORATES)
        ]
        contradicting = [
            item
            for item in evidence
            if item.relation in (EvidenceRelation.CONTRADICTS, EvidenceRelation.WEAKENS)
        ]

        metrics.evidence_strength = self._aggregate_evidence_strength(supporting)
        if not supporting:
            uncertainty_sources.append(UncertaintySource.NEW_CLAIM)
        if contradicting:
            uncertainty_sources.append(UncertaintySource.CONTRADICTORY_EVIDENCE)

        metrics.belief_confidence = self._belief_confidence(claim, supporting, contradicting)
        metrics.freshness_confidence, stale = self._freshness(claim, evidence)
        if stale:
            uncertainty_sources.append(UncertaintySource.STALE_EVIDENCE)

        metrics.consistency_confidence, contradictions = self._consistency(claim, contradicting)
        overall = metrics.overall
        if overall < 0.3:
            uncertainty_sources.append(UncertaintySource.LOW_SOURCE_CREDENCE)

        verdict = self._verdict(claim, evidence, float(overall), contradictions)

        if claim.status == ClaimStatus.INFERRED:
            reason_codes.append("inferred_not_verified")
        elif claim.status == ClaimStatus.USER_ASSERTED:
            reason_codes.append("user_asserted_authoritative")
        elif claim.status == ClaimStatus.VERIFIED:
            reason_codes.append("verified")
        elif claim.status == ClaimStatus.OBSERVED:
            reason_codes.append("observed")
        if contradictions:
            reason_codes.append("has_contradictions")
        if not reason_codes:
            reason_codes.append("insufficient_evidence")

        return BeliefAssessment(
            claim_id=claim.claim_id,
            status=claim.status,
            overall_confidence=overall,
            confidence_metrics=metrics,
            reason_codes=reason_codes,
            evidence_refs=evidence_refs,
            uncertainty_sources=uncertainty_sources,
            contradictions=contradictions,
            verdict=verdict,
        )

    def compare(
        self,
        claim_a: BeliefClaim,
        claim_b: BeliefClaim,
        evidence: list[Evidence],
    ) -> str:
        if claim_a.subject == claim_b.subject and claim_a.predicate == claim_b.predicate:
            return "same" if claim_a.object == claim_b.object else "contradictory"
        if set(claim_a.evidence_ids) & set(claim_b.evidence_ids):
            return "corroborating"
        return "independent"

    def assess_batch(
        self,
        claims: list[BeliefClaim],
        evidence_map: dict[str, list[Evidence]],
    ) -> list[BeliefAssessment]:
        return [self.assess(claim, evidence_map.get(claim.claim_id, [])) for claim in claims]

    def _aggregate_evidence_strength(self, evidence: list[Evidence]) -> float:
        if not evidence:
            return 0.0
        total = 0.0
        weight_sum = 0.0
        for item in evidence:
            weight = EVIDENCE_STRENGTH_WEIGHTS.get(item.strength, 0.5)
            total += weight * item.confidence
            weight_sum += weight
        return total / weight_sum if weight_sum > 0 else 0.0

    def _belief_confidence(
        self,
        claim: BeliefClaim,
        supporting: list[Evidence],
        contradicting: list[Evidence],
    ) -> float:
        supporting_weight = self._aggregate_evidence_strength(supporting) if supporting else 0.0
        contradicting_weight = self._aggregate_evidence_strength(contradicting) if contradicting else 0.0
        source_weight = SOURCE_CREDIBILITY.get(claim.source, 0.5)

        if claim.status == ClaimStatus.VERIFIED:
            base = 0.8 + 0.2 * source_weight
        elif claim.status == ClaimStatus.USER_ASSERTED:
            base = 0.6 + 0.3 * source_weight
        elif claim.status == ClaimStatus.OBSERVED:
            base = 0.4 + 0.4 * source_weight
        elif claim.status == ClaimStatus.INFERRED:
            base = 0.2 + 0.3 * source_weight
        else:
            base = 0.3 + 0.3 * source_weight

        if supporting_weight > 0:
            base = min(1.0, base + 0.2 * supporting_weight)
        if contradicting_weight > 0:
            base = max(0.0, base - 0.3 * contradicting_weight)
        return max(0.0, min(1.0, base))

    @staticmethod
    def _utc(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _freshness(
        self,
        claim: BeliefClaim,
        evidence: list[Evidence],
    ) -> tuple[float, bool]:
        now = datetime.now(timezone.utc)
        reference_time: datetime | None = None
        for item in evidence:
            if item.observed_at is not None:
                observed = self._utc(item.observed_at)
                if reference_time is None or observed > reference_time:
                    reference_time = observed
        if reference_time is None:
            for candidate in (
                claim.temporal.last_verified_at,
                claim.temporal.observed_at,
                claim.temporal.asserted_at,
            ):
                if candidate is not None:
                    reference_time = self._utc(candidate)
                    break
        if reference_time is None:
            return 0.5, True
        age_hours = (now - reference_time).total_seconds() / 3600.0
        threshold = self._staleness_threshold_hours
        freshness = max(0.0, min(1.0, 1.0 - age_hours / threshold)) if threshold > 0 else 0.5
        return freshness, age_hours > threshold

    def _consistency(
        self,
        claim: BeliefClaim,
        contradicting: list[Evidence],
    ) -> tuple[float, list[BeliefContradiction]]:
        contradictions = [
            BeliefContradiction(
                contradiction_id=make_contradiction_id(),
                claim_a_id=claim.claim_id,
                claim_b_id=None,
                kind=ContradictionKind.SOURCE_DISAGREEMENT,
                nature=ContradictionNature.CONTRADICTION,
                severity="medium",
                description=f"Evidence {item.evidence_id} contradicts claim",
                evidence_refs=[item.evidence_id],
                tenant_id=claim.tenant_id,
            )
            for item in contradicting
        ]
        if not contradicting:
            return 1.0, contradictions
        return max(0.0, 1.0 - len(contradicting) * 0.3), contradictions

    def _verdict(
        self,
        claim: BeliefClaim,
        evidence: list[Evidence],
        confidence: float,
        contradictions: list[BeliefContradiction],
    ) -> BeliefVerdict:
        if claim.status in (ClaimStatus.RETRACTED, ClaimStatus.SUPERSEDED):
            return BeliefVerdict.INACTIVE
        if contradictions and not evidence:
            return BeliefVerdict.CONFLICTING_EVIDENCE
        if not evidence:
            return (
                BeliefVerdict.UNKNOWN
                if claim.status == ClaimStatus.UNKNOWN
                else BeliefVerdict.INSUFFICIENT_EVIDENCE
            )
        if contradictions:
            return BeliefVerdict.CONFLICTING
        if not any(
            item.relation in (EvidenceRelation.SUPPORTS, EvidenceRelation.CORROBORATES)
            for item in evidence
        ):
            return BeliefVerdict.INSUFFICIENT_EVIDENCE
        if confidence < 0.2:
            return BeliefVerdict.INSUFFICIENT_EVIDENCE
        if claim.temporal.is_expired():
            return BeliefVerdict.STALE_EVIDENCE
        return BeliefVerdict.ACTIVE

    @staticmethod
    def _parse_categorical_clauses(
        text: str,
    ) -> list[tuple[str, str, str]] | None:
        """Parse unambiguous open-world categorical statements.

        Returns a list of ``(kind, left, right)`` tuples where ``kind`` is one of:
        - ``"all"``: ``All <left> are <right>`` / ``Every <left> is <right>``
        - ``"no"``: ``No <left> is/are <right>``
        - ``"is"``: ``<left> is [a|an] <right>``
        - ``"is_not"``: ``<left> is not [a|an] <right>``

        Returns ``None`` if any non-empty sentence falls outside unambiguous
        categorical form (e.g. general natural-language prose).
        """
        raw = str(text or "").strip()
        if not raw:
            return None
        sentences = [
            s.strip() for s in re.split(r"[.!?;]+", raw) if s.strip()
        ]
        if not sentences:
            return None
        term = r"([A-Za-z0-9][A-Za-z0-9 _-]{0,40})"
        all_re = re.compile(
            rf"^(?:all|every)\s+{term}\s+(?:are|is)\s+(?:a\s+|an\s+)?{term}$",
            re.IGNORECASE,
        )
        no_re = re.compile(
            rf"^no\s+{term}\s+(?:are|is)\s+(?:a\s+|an\s+)?{term}$",
            re.IGNORECASE,
        )
        is_not_re = re.compile(
            rf"^{term}\s+is\s+not\s+(?:a\s+|an\s+)?{term}$",
            re.IGNORECASE,
        )
        is_re = re.compile(
            rf"^{term}\s+is\s+(?:a\s+|an\s+)?{term}$",
            re.IGNORECASE,
        )
        # Disallow conditional/modal/compound prose words inside atomic terms.
        prose_stop = re.compile(
            r"\b(?:if|then|because|therefore|since|or|and|not|unless|might|may|could|should|would|can|cannot|will)\b",
            re.IGNORECASE,
        )
        parsed: list[tuple[str, str, str]] = []
        for sentence in sentences:
            match = all_re.match(sentence)
            if match:
                kind = "all"
            else:
                match = no_re.match(sentence)
                if match:
                    kind = "no"
                else:
                    match = is_not_re.match(sentence)
                    if match:
                        kind = "is_not"
                    else:
                        match = is_re.match(sentence)
                        if match:
                            kind = "is"
                        else:
                            return None
            left = " ".join(match.group(1).strip().casefold().split())
            right = " ".join(match.group(2).strip().casefold().split())
            if not left or not right or prose_stop.search(left) or prose_stop.search(right):
                return None
            parsed.append((kind, left, right))
        return parsed

    @staticmethod
    def _parse_number_phrase(tokens: list[str]) -> int | None:
        """Parse a bounded English or digit number phrase (0..999999).

        Accepts digits (``"4"``, ``"500"``) and unambiguous English compounds
        (``"four"``, ``"twenty three"``, ``"two thousand four hundred"``).
        Returns ``None`` for empty, oversized, or out-of-grammar phrases.
        """
        small = {
            "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
            "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
            "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
            "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
            "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
            "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
            "ninety": 90,
        }
        words: list[str] = []
        for token in tokens:
            parts = str(token).casefold().split("-")
            words.extend(part for part in parts if part)
        if not words or len(words) > 8:
            return None
        total = 0
        current = 0
        saw_units = False
        saw_tens = False
        for word in words:
            if word.isdigit():
                if len(words) != 1:
                    return None
                value = int(word)
                if value > 999999:
                    return None
                return value
            if word not in small and word not in ("hundred", "thousand"):
                return None
            if word in small:
                value = small[word]
                if value >= 20:
                    if saw_units or saw_tens:
                        return None
                    saw_tens = True
                elif value >= 10:
                    if saw_units or saw_tens:
                        return None
                    saw_tens = True
                else:
                    if saw_units:
                        return None
                    saw_units = True
                current += value
            elif word == "hundred":
                if current == 0 or current > 9:
                    return None
                current *= 100
                saw_units = False
                saw_tens = False
            else:  # thousand
                if current == 0:
                    return None
                total += current * 1000
                current = 0
                saw_units = False
                saw_tens = False
        total += current
        if total > 999999:
            return None
        return total

    @staticmethod
    def _parse_quantity_clauses(
        text: str,
    ) -> list[tuple[str, str, str, int]] | None:
        """Parse unambiguous count statements: base counts and count deltas.

        Returns a list of ``(kind, subject_or_none, noun, value)`` tuples where
        ``kind`` is one of:
        - ``"count"``: ``The <subject> contains exactly <N> <noun>.``
        - ``"delta+"`` / ``"delta-"``: ``<N> <noun> are added/removed.``
        - ``"zero+"`` / ``"zero-"``: ``None are added/removed.`` /
          ``No <noun> are added/removed.``

        Delta clauses report ``subject=None``. Returns ``None`` if any
        non-empty sentence falls outside the unambiguous grammar.
        """
        raw = str(text or "").strip()
        if not raw:
            return None
        sentences = [s.strip() for s in re.split(r"[.!?;]+", raw) if s.strip()]
        if not sentences:
            return None
        count_re = re.compile(
            r"^(?:the|this|that|these|those|a|an)\s+"
            r"(?P<subject>[A-Za-z0-9][A-Za-z0-9 _-]{0,48}?)\s+"
            r"(?P<verb>contains|contain|has|have|holds|held)\s+"
            r"exactly\s+(?P<quantity>[A-Za-z0-9][A-Za-z0-9 _-]*)$",
            re.IGNORECASE,
        )
        delta_re = re.compile(
            r"^(?P<quantity>[A-Za-z0-9][A-Za-z0-9 _-]*)\s+"
            r"(?P<noun>[A-Za-z][A-Za-z-]{0,40})\s+"
            r"(?P<be>are|is|were|was)\s+(?P<op>removed|added)$",
            re.IGNORECASE,
        )
        none_re = re.compile(
            r"^none\s+(?P<be>are|is|were|was)\s+(?P<op>removed|added)$",
            re.IGNORECASE,
        )
        no_re = re.compile(
            r"^no\s+(?P<noun>[A-Za-z][A-Za-z-]{0,40})\s+"
            r"(?P<be>are|is|were|was)\s+(?P<op>removed|added)$",
            re.IGNORECASE,
        )

        def norm_subject(value: str) -> str:
            return " ".join(value.strip().casefold().split())

        def parse_base_quantity(quantity: str) -> tuple[int, str] | None:
            tokens = quantity.strip().casefold().split()
            if len(tokens) < 2:
                return None
            noun = tokens[-1]
            if not re.fullmatch(r"[a-z][a-z-]{0,40}", noun):
                return None
            value = BeliefEngine._parse_number_phrase(tokens[:-1])
            if value is None:
                return None
            return value, noun

        def parse_delta_tokens(tokens: list[str]) -> tuple[str, str, int] | None:
            """Parse ``<N> <noun> are removed/added`` from raw word tokens.

            Token-anchored so the number phrase can never swallow a
            conjunction: ``X removed and none are added`` fails here (noun
            ``none``) and is retried as a conjunction of two clauses.
            """
            if len(tokens) < 4 or len(tokens) > 11:
                return None
            be = tokens[-2].casefold()
            op = tokens[-1].casefold()
            if be not in ("are", "is", "were", "was"):
                return None
            if op not in ("removed", "added"):
                return None
            noun = tokens[-3].casefold()
            if not re.fullmatch(r"[a-z][a-z-]{0,40}", noun) or noun in ("and", "none", "no"):
                return None
            value = BeliefEngine._parse_number_phrase(tokens[:-3])
            if value is None or value == 0:
                return None
            kind = "delta-" if op == "removed" else "delta+"
            return kind, noun, value

        parsed: list[tuple[str, str | None, str, int]] = []
        for sentence in sentences:
            match = count_re.match(sentence)
            if match:
                quantity = parse_base_quantity(match.group("quantity"))
                if quantity is None:
                    return None
                value, noun = quantity
                subject = norm_subject(match.group("subject"))
                if not subject:
                    return None
                parsed.append(("count", subject, noun, value))
                continue
            match = delta_re.match(sentence)
            if match:
                delta = parse_delta_tokens(sentence.split())
                if delta is not None:
                    kind, noun, value = delta
                    parsed.append((kind, None, noun, value))
                    continue
                if not re.search(r"\s+and\s+", sentence, re.IGNORECASE):
                    return None
            match = no_re.match(sentence)
            if match:
                noun = match.group("noun").casefold()
                kind = "zero-" if match.group("op").casefold() == "removed" else "zero+"
                parsed.append((kind, None, noun, 0))
                continue
            match = none_re.match(sentence)
            if match:
                kind = "zero-" if match.group("op").casefold() == "removed" else "zero+"
                parsed.append((kind, None, "", 0))
                continue
            parts = re.split(r"\s+and\s+", sentence, flags=re.IGNORECASE)
            if len(parts) == 2:
                resolved: list[tuple[str, str | None, str, int]] = []
                ok = True
                for part in parts:
                    part_match = delta_re.match(part)
                    if part_match:
                        delta = parse_delta_tokens(part.split())
                        if delta is None:
                            ok = False
                            break
                        kind, noun, value = delta
                        resolved.append((kind, None, noun, value))
                        continue
                    part_match = no_re.match(part)
                    if part_match:
                        noun = part_match.group("noun").casefold()
                        kind = (
                            "zero-"
                            if part_match.group("op").casefold() == "removed"
                            else "zero+"
                        )
                        resolved.append((kind, None, noun, 0))
                        continue
                    part_match = none_re.match(part)
                    if part_match:
                        kind = (
                            "zero-"
                            if part_match.group("op").casefold() == "removed"
                            else "zero+"
                        )
                        resolved.append((kind, None, "", 0))
                        continue
                    ok = False
                    break
                if ok:
                    parsed.extend(resolved)
                    continue
            return None
        return parsed or None

    def assess_quantity_entailment(
        self,
        premises: tuple[str, ...],
        candidate: str,
    ) -> BeliefAssessment | None:
        """Assess deterministic count arithmetic entailment via BeliefEngine.

        Returns a ``BeliefAssessment`` only when every premise and candidate
        sentence is an unambiguous exact-count statement and the candidate
        shares the premise referent (same head noun and noun, and introduces
        no subject modifier the premise lacks). Derives
        ``initial + additions - removals`` and compares it to the claimed
        count. Returns ``None`` for general natural-language prose so the
        governed model assessor handles it.
        """
        cand_clauses = self._parse_quantity_clauses(candidate)
        if not cand_clauses or any(kind != "count" for kind, *_ in cand_clauses):
            return None
        if len(cand_clauses) != 1:
            return None
        cand_kind, cand_subject, cand_noun, cand_count = cand_clauses[0]

        clauses: list[tuple[str, str | None, str, int]] = []
        for premise in premises:
            premise_clauses = self._parse_quantity_clauses(premise)
            if not premise_clauses:
                return None
            clauses.extend(premise_clauses)

        bases: dict[tuple[str, str], int] = {}
        deltas: list[tuple[str, str, int]] = []
        for kind, subject, noun, value in clauses:
            if kind == "count":
                key = (subject or "", noun)
                if key in bases and bases[key] != value:
                    return None
                bases[key] = value
            elif kind in ("delta+", "delta-"):
                deltas.append((kind, noun, value))
            else:  # zero+ / zero-
                deltas.append((kind, noun, 0))

        cand_subject_words = set(cand_subject.split())
        base: int | None = None
        for (subject, noun), value in bases.items():
            subject_words = set(subject.split())
            if (
                noun == cand_noun
                and subject_words
                and subject.split()[-1] == cand_subject.split()[-1]
                and cand_subject_words <= subject_words
            ):
                if base is not None:
                    return None
                base = value
        if base is None:
            return None

        derived = base
        for kind, noun, value in deltas:
            if noun == "":
                if len(bases) != 1:
                    return None
                noun = next(iter(bases))[1]
            if noun != cand_noun:
                return None
            if kind == "delta+":
                derived += value
            elif kind == "delta-":
                derived -= value

        relation: EvidenceRelation = (
            EvidenceRelation.SUPPORTS
            if derived == cand_count
            else EvidenceRelation.CONTRADICTS
        )
        now = datetime.now(timezone.utc)
        temporal = ClaimTemporalValidity(
            asserted_at=now,
            observed_at=now,
            valid_from=None,
            valid_until=None,
            last_verified_at=now,
        )
        claim = BeliefClaim(
            claim_id="quantity_candidate",
            subject=cand_subject,
            predicate=f"count:{cand_noun}",
            object=str(cand_count),
            status=ClaimStatus.INFERRED,
            source=EvidenceType.SYSTEM_INFERENCE,
            source_ref="premise_assessment",
            scope=ClaimScope.SESSION,
            confidence=0.8,
            tenant_id="runtime",
            user_id="runtime",
            claim_format="quantity",
            provenance="belief_engine_quantity",
            evidence_ids=[],
            contradictions=[],
            superseded_by=None,
            version=1,
            temporal=temporal,
        )
        evidence = [
            Evidence(
                evidence_id=f"premise:{ordinal}",
                type=EvidenceType.OBSERVATION,
                relation=relation,
                strength=EvidenceStrength.DEFINITIVE,
                confidence=1.0,
                observed_at=now,
                tenant_id="runtime",
                user_id="runtime",
                source="premise_input",
                source_ref=f"premise:{ordinal}",
                content=premise[:200],
                summary=premise[:200],
            )
            for ordinal, premise in enumerate(premises)
        ]
        return self.assess(claim, evidence)

    def assess_categorical_entailment(
        self,
        premises: tuple[str, ...],
        candidate: str,
    ) -> BeliefAssessment | None:
        """Assess open-world categorical entailment via canonical BeliefEngine.

        Returns a ``BeliefAssessment`` only when every sentence in ``premises``
        and ``candidate`` is an unambiguous categorical/propositional clause.
        Returns ``None`` for general natural-language prose so the governed
        model assessor handles it.
        """
        cand_clauses = self._parse_categorical_clauses(candidate)
        if not cand_clauses:
            return None
        premise_clauses: list[tuple[int, str, str, str]] = []
        for ordinal, premise in enumerate(premises):
            clauses = self._parse_categorical_clauses(premise)
            if not clauses:
                return None
            for kind, left, right in clauses:
                premise_clauses.append((ordinal, kind, left, right))

        # Build open-world deductive closure:
        # subset[P] = {Q | All P are Q}
        # disjoint[P] = {Q | No P is Q} (symmetric)
        # pos[S] = {P | S is P}
        # neg[S] = {P | S is not P}
        subset: dict[str, set[str]] = {}
        disjoint: dict[str, set[str]] = {}
        pos: dict[str, set[str]] = {}
        neg: dict[str, set[str]] = {}
        for _ord, kind, left, right in premise_clauses:
            if kind == "all":
                subset.setdefault(left, set()).add(right)
            elif kind == "no":
                disjoint.setdefault(left, set()).add(right)
                disjoint.setdefault(right, set()).add(left)
            elif kind == "is":
                pos.setdefault(left, set()).add(right)
            elif kind == "is_not":
                neg.setdefault(left, set()).add(right)

        # Fixed-point transitive closure (bounded by finite predicate/subject set).
        changed = True
        while changed:
            changed = False
            for p in list(subset):
                for q in list(subset[p]):
                    for r in subset.get(q, ()):
                        if r not in subset[p]:
                            subset[p].add(r)
                            changed = True
                    # Bounded transitive & symmetric exclusion:
                    # All P are Q and No Q is R entails No P is R (and No R is P),
                    # even under empty-class semantics (vacuously true if P is empty).
                    # Never propagates upward (All P are Q and No P is R does not entail No Q is R).
                    for r in list(disjoint.get(q, ())):
                        if r not in disjoint.setdefault(p, set()):
                            disjoint[p].add(r)
                            changed = True
                        if p not in disjoint.setdefault(r, set()):
                            disjoint[r].add(p)
                            changed = True
            for s in list(pos):
                for p in list(pos[s]):
                    for q in subset.get(p, ()):
                        if q not in pos[s]:
                            pos[s].add(q)
                            changed = True
                    for q in disjoint.get(p, ()):
                        if q not in neg.setdefault(s, set()):
                            neg[s].add(q)
                            changed = True
            for s in list(neg):
                for q in list(neg[s]):
                    for p, qs in subset.items():
                        if q in qs and p not in neg[s]:
                            neg[s].add(p)
                            changed = True

        # A named member cannot simultaneously belong and not belong to a
        # class in this formal fragment. Universal rules alone may still be
        # consistent with empty classes. Do not select a side or fall back to
        # the provider when the admitted premise set itself is inconsistent.
        inconsistent_premises = any(
            memberships & neg.get(subject, set())
            for subject, memberships in pos.items()
        )

        # Check each candidate clause against open-world closure.
        all_supported = True
        any_contradicted = False
        for kind, left, right in cand_clauses:
            if kind == "is":
                entailed = right in pos.get(left, set())
                refuted = right in neg.get(left, set())
            elif kind == "is_not":
                entailed = right in neg.get(left, set())
                refuted = right in pos.get(left, set())
            elif kind == "all":
                entailed = left == right or right in subset.get(left, set())
                # Disjointness alone does not establish that the subject class
                # has members. Refute a universal only with a counterexample.
                refuted = any(
                    left in pos.get(s, set()) and right in neg.get(s, set())
                    for s in pos
                )
            else:  # "no"
                entailed = right in disjoint.get(left, set())
                # A subset relation can hold for an empty class. A shared
                # member, not the relation itself, refutes disjointness.
                refuted = any(
                    left in pos.get(s, set()) and right in pos.get(s, set())
                    for s in pos
                )
            if refuted:
                any_contradicted = True
            if not entailed:
                all_supported = False

        relation: EvidenceRelation | None = (
            EvidenceRelation.CONTRADICTS
            if any_contradicted
            else (EvidenceRelation.SUPPORTS if all_supported else None)
        )
        if inconsistent_premises:
            relation = None
        now = datetime.now(timezone.utc)
        temporal = ClaimTemporalValidity(
            asserted_at=now,
            observed_at=now,
            valid_from=None,
            valid_until=None,
            last_verified_at=now,
        )
        claim = BeliefClaim(
            claim_id="categorical_candidate",
            subject=cand_clauses[0][1],
            predicate=cand_clauses[0][0],
            object=cand_clauses[0][2],
            status=ClaimStatus.INFERRED,
            source=EvidenceType.SYSTEM_INFERENCE,
            source_ref="premise_assessment",
            scope=ClaimScope.SESSION,
            confidence=0.8,
            tenant_id="runtime",
            user_id="runtime",
            claim_format="categorical",
            provenance="belief_engine_categorical",
            evidence_ids=[],
            contradictions=[],
            superseded_by=None,
            version=1,
            temporal=temporal,
        )
        evidence = (
            [
                Evidence(
                    evidence_id=f"premise:{ordinal}",
                    type=EvidenceType.OBSERVATION,
                    relation=relation,
                    strength=EvidenceStrength.DEFINITIVE,
                    confidence=1.0,
                    observed_at=now,
                    tenant_id="runtime",
                    user_id="runtime",
                    source="premise_input",
                    source_ref=f"premise:{ordinal}",
                    content=premise[:200],
                    summary=premise[:200],
                )
                for ordinal, premise in enumerate(premises)
            ]
            if relation is not None
            else []
        )
        assessment = self.assess(claim, evidence)
        if inconsistent_premises:
            assessment.reason_codes.append("inconsistent_premises")
            assessment.uncertainty_sources.append(
                UncertaintySource.CONTRADICTORY_EVIDENCE
            )
        return assessment


__all__ = ["BeliefEngine"]
