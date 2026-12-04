"""Belief assessment engine for AI-Karen reasoning.

Evaluates claims against evidence using pure cognitive logic only.
"""

from __future__ import annotations

import logging
import re
from collections import deque
from datetime import datetime, timezone
from fractions import Fraction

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
    FormalLiteral,
    FormalImplication,
    FormalPremise,
    _FORMAL_MAX_PREMISES,
    FormalEntailmentInput,
    FormalDerivationKind,
    FormalDerivation,
    QuantityState,
    QuantitySnapshot,
    QuantityTransition,
    QuantityPremise,
    QuantityEntailmentInput,
    UncertaintySource,
    make_contradiction_id,
)

logger = logging.getLogger(__name__)

# Bound input work before scanning/splitting, independently of closure size.
# Matches the existing formalization input character envelope, not a model limit.
_CATEGORICAL_MAX_INPUT_CHARS = 65536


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

    def assess_formal_entailment(self, binding: FormalEntailmentInput) -> FormalDerivation:
        """Decide a literal in the bounded, explicitly supplied 2-CNF fragment.

        An implication A -> B supplies edges A -> B and not B -> not A.
        A fact A supplies not A -> A. Inconsistent assumptions abstain.
        The result is conditional on these exact formal inputs, not on any
        asserted correspondence to natural language or the external world.
        """
        if type(binding) is not FormalEntailmentInput:
            raise ValueError("invalid_formal_entailment_input")

        graph: dict[FormalLiteral, list[tuple[FormalLiteral, int]]] = {}
        symbols = {binding.candidate.symbol}

        def edge(left: FormalLiteral, right: FormalLiteral, ordinal: int) -> None:
            graph.setdefault(left, []).append((right, ordinal))
            symbols.update((left.symbol, right.symbol))

        for ordinal, premise in enumerate(binding.premises):
            if type(premise) is FormalLiteral:
                edge(premise.negated(), premise, ordinal)
            else:
                edge(premise.antecedent, premise.consequent, ordinal)
                edge(premise.consequent.negated(), premise.antecedent.negated(), ordinal)

        def path(start: FormalLiteral, end: FormalLiteral) -> tuple[int, ...] | None:
            # Iterative traversal; bounded by the validated premise inventory.
            seen = {start}
            pending = deque([start])
            parents: dict[FormalLiteral, tuple[FormalLiteral, int]] = {}
            while pending:
                current = pending.popleft()
                for target, ordinal in graph.get(current, ()):
                    if target in seen:
                        continue
                    seen.add(target)
                    parents[target] = (current, ordinal)
                    if target == end:
                        refs: list[int] = []
                        while target != start:
                            target, used = parents[target]
                            refs.append(used)
                        return tuple(sorted(set(refs)))
                    pending.append(target)
            return None

        digest = binding.input_sha256

        # A 2-CNF conjunction is unsatisfiable exactly when a literal and
        # its negation are mutually reachable. Test the entire assumption
        # set, including contradictions unrelated to the query.
        for symbol in sorted(symbols):
            positive = FormalLiteral(symbol)
            negative = positive.negated()
            forward = path(positive, negative)
            if forward is not None:
                backward = path(negative, positive)
                if backward is not None:
                    return FormalDerivation(
                        digest, FormalDerivationKind.INCONSISTENT,
                        tuple(sorted(set(forward + backward))),
                    )

        query = binding.candidate
        support = path(query.negated(), query)
        if support is not None:
            return FormalDerivation(digest, FormalDerivationKind.ENTAILED, support)
        refutation = path(query, query.negated())
        if refutation is not None:
            return FormalDerivation(digest, FormalDerivationKind.REFUTED, refutation)
        return FormalDerivation(digest, FormalDerivationKind.UNDETERMINED, ())

    def assess_quantity_entailment(self, binding: QuantityEntailmentInput) -> FormalDerivation:
        """Check exact additive equalities with open-world missing intervals.

        Relative potentials solve each connected component. Only an explicit
        snapshot anchors an absolute value. Inconsistent constraints anywhere
        in the assumption set prevent an arbitrary conclusion. Signed rational
        quantities are unrestricted by physical domain assumptions.
        """
        if type(binding) is not QuantityEntailmentInput:
            raise ValueError("invalid_quantity_entailment_input")

        graph: dict[QuantityState, list[tuple[QuantityState, Fraction, int]]] = {}
        anchors: dict[QuantityState, list[tuple[Fraction, int]]] = {}
        for ordinal, premise in enumerate(binding.premises):
            state = premise.state
            graph.setdefault(state, [])
            if type(premise) is QuantitySnapshot:
                anchors.setdefault(state, []).append((premise.value, ordinal))
            else:
                target = state.successor()
                graph[state].append((target, premise.delta, ordinal))
                graph.setdefault(target, []).append((state, -premise.delta, ordinal))

        query = binding.candidate
        graph.setdefault(query.state, [])
        digest = binding.input_sha256

        def derive(kind: FormalDerivationKind, refs: set[int]) -> FormalDerivation:
            return FormalDerivation(digest, kind, tuple(sorted(refs)))

        visited: set[QuantityState] = set()
        conclusion = derive(FormalDerivationKind.UNDETERMINED, set())
        for root in graph:
            if root in visited:
                continue
            offsets = {root: Fraction(0)}
            paths: dict[QuantityState, set[int]] = {root: set()}
            pending = deque([root])
            visited.add(root)
            while pending:
                state = pending.popleft()
                for target, delta, ordinal in graph[state]:
                    offset = offsets[state] + delta
                    refs = paths[state] | {ordinal}
                    if target in offsets:
                        if offsets[target] != offset:
                            return derive(FormalDerivationKind.INCONSISTENT, refs | paths[target])
                        continue
                    offsets[target] = offset
                    paths[target] = refs
                    visited.add(target)
                    pending.append(target)

            root_value: Fraction | None = None
            root_refs: set[int] = set()
            for state, offset in offsets.items():
                for value, ordinal in anchors.get(state, ()):
                    proposed = value - offset
                    refs = paths[state] | {ordinal}
                    if root_value is None:
                        root_value, root_refs = proposed, refs
                    elif root_value != proposed:
                        return derive(FormalDerivationKind.INCONSISTENT, refs | root_refs)

            if query.state in offsets and root_value is not None:
                actual = root_value + offsets[query.state]
                conclusion = derive(
                    FormalDerivationKind.ENTAILED if actual == query.value
                    else FormalDerivationKind.REFUTED,
                    root_refs | paths[query.state],
                )
        return conclusion

    @staticmethod
    def bind_explicit_formal_source(
        premises: tuple[str, ...], candidate: str,
    ) -> FormalEntailmentInput | QuantityEntailmentInput | None:
        """Bind complete explicitly formal source statements, not prose.

        Canonical v1 grammar (one statement per source item):
            formal:v1 fact +P
            formal:v1 implies +P -Q
            formal:v1 snapshot tank volume L 0 1/2
            formal:v1 delta tank volume L 0 -1/4

        No whitespace, number or identifier normalization is permitted.
        Thus the canonical typed binding uniquely identifies the source
        statements, their order and the candidate. A model-generated
        rendering is NOT authority to reinterpret natural-language input.
        Unsupported, mixed or partial source returns None, not a judgment.
        """
        if (
            type(premises) is not tuple
            or len(premises) > _FORMAL_MAX_PREMISES
            or type(candidate) is not str
            or any(type(p) is not str for p in premises)
        ):
            return None

        def literal(token: str) -> FormalLiteral:
            if token[:1] not in ("+", "-"):
                raise ValueError("invalid_explicit_formal_literal")
            return FormalLiteral(token[1:], token[0] == "+")

        def parse(text: str) -> FormalPremise | QuantityPremise:
            # Bounds precede splitting and integer conversion.
            if len(text) > 256 or not text.isascii():
                raise ValueError("invalid_explicit_formal_source")
            parts = text.split(" ")
            if len(parts) < 2 or parts[0] != "formal:v1":
                raise ValueError("invalid_explicit_formal_source")
            kind = parts[1]
            if kind == "fact" and len(parts) == 3:
                return literal(parts[2])
            if kind == "implies" and len(parts) == 4:
                return FormalImplication(literal(parts[2]), literal(parts[3]))
            if kind in ("snapshot", "delta") and len(parts) == 7:
                step = int(parts[5])
                if str(step) != parts[5]:
                    raise ValueError("noncanonical_quantity_step")
                state = QuantityState(parts[2], parts[3], parts[4], step)
                numerator, denominator = parts[6].split("/")
                value = Fraction(int(numerator), int(denominator))
                if f"{value.numerator}/{value.denominator}" != parts[6]:
                    raise ValueError("noncanonical_quantity_fraction")
                if kind == "snapshot":
                    return QuantitySnapshot(state, value)
                return QuantityTransition(state, value)
            raise ValueError("invalid_explicit_formal_statement")

        try:
            query = parse(candidate)
            assumptions = tuple(parse(premise) for premise in premises)
            if type(query) is FormalLiteral:
                return FormalEntailmentInput(assumptions, query)
            if type(query) is QuantitySnapshot:
                return QuantityEntailmentInput(assumptions, query)
        except (ValueError, ZeroDivisionError):
            return None
        return None

    def assess_explicit_formal_source(
        self, premises: tuple[str, ...], candidate: str,
    ) -> FormalDerivation | None:
        """Evaluate only a full canonical source binding; no prose fallback here."""
        binding = self.bind_explicit_formal_source(premises, candidate)
        if type(binding) is FormalEntailmentInput:
            return self.assess_formal_entailment(binding)
        if type(binding) is QuantityEntailmentInput:
            return self.assess_quantity_entailment(binding)
        return None

    def verifies_explicit_formal_derivation(
        self, premises: tuple[str, ...], candidate: str, derivation: FormalDerivation,
    ) -> bool:
        """Rebind original source and replay, not an independently supplied interpretation."""
        return (
            type(derivation) is FormalDerivation
            and self.assess_explicit_formal_source(premises, candidate) == derivation
        )

    def verifies_formal_derivation(
        self, binding: FormalEntailmentInput | QuantityEntailmentInput,
        derivation: FormalDerivation,
    ) -> bool:
        """Replay the matching versioned input; never trust caller-built results."""
        if type(derivation) is not FormalDerivation:
            return False
        if type(binding) is FormalEntailmentInput:
            return self.assess_formal_entailment(binding) == derivation
        if type(binding) is QuantityEntailmentInput:
            return self.assess_quantity_entailment(binding) == derivation
        return False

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

        This compatibility fragment admits single ASCII symbolic identifiers,
        not arbitrary natural-language noun phrases, numerical values or
        nested grammatical constructions. Unsupported prose remains the
        governed model assessor's responsibility; no semantic equivalence
        is inferred from a multiword phrase.

        Returns ``None`` if any non-empty sentence falls outside the fragment.
        """
        # A question is not an asserted premise or a candidate proposition.
        # Reject the entire input rather than erase interrogative punctuation
        # and derive a conclusion from the resulting fabricated assertion.
        if (
            type(text) is not str
            or len(text) > _CATEGORICAL_MAX_INPUT_CHARS
            or not text.isascii()
            or "?" in text
        ):
            return None
        raw = text.strip()
        if not raw:
            return None
        sentences = [
            s.strip()
            for s in re.split(r"[.!;]+", raw, maxsplit=_FORMAL_MAX_PREMISES + 1)
            if s.strip()
        ]
        if not sentences or len(sentences) > _FORMAL_MAX_PREMISES:
            return None
        # Do not let greedy multiword matches consume quantifiers, copulas,
        # modifiers, or embedded assertions as if they were atomic symbols.
        term = r"([A-Za-z][A-Za-z0-9_-]{0,40})"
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
        # Reserve grammar words even when they appear alone in a symbol
        # position. This is a bounded symbolic fragment, not a prose classifier.
        prose_stop = re.compile(
            r"\b(?:if|then|because|therefore|since|or|and|not|unless|might|may|could|should|would|can|cannot|will"
            r"|is|are|all|every|no|some|any|each|either|neither|only|most|many|few|several|exactly)\b",
            re.IGNORECASE | re.ASCII,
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
    def _categorical_closure(
        clauses: list[tuple[str, str, str]],
    ) -> tuple[
        dict[str, set[str]], dict[str, set[str]],
        dict[str, set[str]], dict[str, set[str]], set[str], bool,
    ]:
        """One closure for asserted assumptions and hypothetical conjunctions."""
        # Build open-world deductive closure:
        # subset[P] = {Q | All P are Q}
        # disjoint[P] = {Q | No P is Q} (symmetric)
        # pos[S] = {P | S is P}
        # neg[S] = {P | S is not P}
        subset: dict[str, set[str]] = {}
        disjoint: dict[str, set[str]] = {}
        pos: dict[str, set[str]] = {}
        neg: dict[str, set[str]] = {}
        for kind, left, right in clauses:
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

        # Self-disjointness in the existing closure proves a class empty.
        # Absence of known members does not. Subclasses of empty classes
        # already inherit self-disjointness through exclusion propagation.
        empty = {p for p, excluded in disjoint.items() if p in excluded}

        # A named member cannot simultaneously belong and not belong to a
        # class in this formal fragment. Universal rules alone may still be
        # consistent with empty classes. Do not select a side or fall back to
        # the provider when the admitted premise set itself is inconsistent.
        inconsistent = any(
            memberships & (neg.get(subject, set()) | empty)
            for subject, memberships in pos.items()
        )

        return subset, disjoint, pos, neg, empty, inconsistent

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
        if type(premises) is not tuple or not premises or len(premises) > _FORMAL_MAX_PREMISES:
            return None
        # Reject oversized aggregate inputs before invoking the parser or
        # constructing any closure. Exact strings avoid arbitrary coercion.
        if (
            type(candidate) is not str
            or len(candidate) > _CATEGORICAL_MAX_INPUT_CHARS
            or any(type(premise) is not str for premise in premises)
            or sum(map(len, premises)) > _CATEGORICAL_MAX_INPUT_CHARS
        ):
            return None
        cand_clauses = self._parse_categorical_clauses(candidate)
        if not cand_clauses or len(cand_clauses) > _FORMAL_MAX_PREMISES:
            return None
        premise_clauses: list[tuple[str, str, str]] = []
        for premise in premises:
            clauses = self._parse_categorical_clauses(premise)
            if not clauses or len(premise_clauses) + len(clauses) > _FORMAL_MAX_PREMISES:
                return None
            premise_clauses.extend(clauses)

        subset, disjoint, pos, neg, empty, inconsistent_premises = self._categorical_closure(
            premise_clauses,
        )

        # Check each candidate clause against open-world closure.
        all_supported = True
        any_contradicted = False
        for kind, left, right in cand_clauses:
            if kind == "is":
                entailed = right in pos.get(left, set())
                refuted = right in empty or right in neg.get(left, set())
            elif kind == "is_not":
                entailed = right in empty or right in neg.get(left, set())
                refuted = right in pos.get(left, set())
            elif kind == "all":
                entailed = left in empty or left == right or right in subset.get(left, set())
                # Disjointness alone does not establish that the subject class
                # has members. Refute a universal only with a counterexample.
                refuted = any(
                    left in pos.get(s, set()) and (right in empty or right in neg.get(s, set()))
                    for s in pos
                )
            else:  # "no"
                entailed = left in empty or right in empty or right in disjoint.get(left, set())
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

        # A conjunction can be impossible even when each clause individually
        # remains possible. Test its hypothetical addition in a fresh closure,
        # not by treating any candidate clause as an original premise.
        if (
            not inconsistent_premises and not all_supported
            and not any_contradicted and len(cand_clauses) > 1
        ):
            _, _, _, _, _, any_contradicted = self._categorical_closure(
                premise_clauses + cand_clauses,
            )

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
