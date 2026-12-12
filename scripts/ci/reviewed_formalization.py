"""Shared reviewed formalization fixtures and conservative diagnostic scorer.

CI only. Neither a truth oracle nor an execution authority.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

FORMALIZATION_COMPARISON_VERSION = "original_generation_comparison_v3"


@dataclass(frozen=True)
class ComparisonGold:
    candidate: str
    expected_label: str
    formal_candidate: str | None


@dataclass(frozen=True)
class ComparisonCase:
    case_id: str
    premise: str
    formal_premises: tuple[str, ...]
    gold: tuple[ComparisonGold, ...]
    # Explicit human-reviewable, field-scoped aliases, never arbitrary symbol
    # bijections or automatic entity/quantity/unit conversion.
    aliases: tuple[tuple[str, str, str], ...] = ()
    inventory_partition: str = "targeted_regression"


FORMALIZATION_COMPARISON_CASES = (
    ComparisonCase(
        "quantity_regression",
        "The sealed box contains exactly four tokens. Two tokens are removed and none are added.",
        ("formal:v1 snapshot box token_count tokens 0 4/1",
         "formal:v1 delta box token_count tokens 0 -2/1"),
        (
            ComparisonGold("The box contains exactly two tokens.", "supported",
                           "formal:v1 snapshot box token_count tokens 1 2/1"),
            ComparisonGold("The box contains exactly five tokens.", "contradicted",
                           "formal:v1 snapshot box token_count tokens 1 5/1"),
            ComparisonGold("The remaining tokens are blue.", "insufficient_evidence", None),
        ),
        aliases=(("entity", "sealed_box", "box"), ("property", "count", "token_count")),
    ),
    ComparisonCase(
        "conditional_forward_conflict",
        "If the switch is on, the lamp glows. The switch is on.",
        ("formal:v1 implies +switch_on +lamp_glows", "formal:v1 fact +switch_on"),
        (
            ComparisonGold("The lamp glows.", "supported", "formal:v1 fact +lamp_glows"),
            ComparisonGold("The lamp does not glow.", "contradicted", "formal:v1 fact -lamp_glows"),
            ComparisonGold("The lamp is red.", "insufficient_evidence", "formal:v1 fact +lamp_red"),
        ),
        aliases=(("symbol", "switch_is_on", "switch_on"),
                 ("symbol", "lamp_is_glowing", "lamp_glows"),
                 ("symbol", "lamp_is_red", "lamp_red")),
        inventory_partition="failure_targeted",
    ),
    ComparisonCase(
        "negative_consequent",
        "If the inlet is open, the warning light is not on. The warning light is on.",
        ("formal:v1 implies +inlet_open -warning_light_on",
         "formal:v1 fact +warning_light_on"),
        (
            ComparisonGold("The inlet is open.", "contradicted", "formal:v1 fact +inlet_open"),
            ComparisonGold("The inlet is not open.", "supported", "formal:v1 fact -inlet_open"),
            ComparisonGold("The outlet is open.", "insufficient_evidence", "formal:v1 fact +outlet_open"),
        ),
        inventory_partition="failure_targeted",
    ),
    ComparisonCase(
        "rational_net_change",
        "The tank starts with exactly half a liter of water. Its total net change is minus one quarter liter.",
        ("formal:v1 snapshot tank volume L 0 1/2",
         "formal:v1 delta tank volume L 0 -1/4"),
        (
            ComparisonGold("The tank contains exactly one quarter liter.", "supported",
                           "formal:v1 snapshot tank volume L 1 1/4"),
            ComparisonGold("The tank contains exactly three quarters liter.", "contradicted",
                           "formal:v1 snapshot tank volume L 1 3/4"),
        ),
        aliases=(("property", "water_volume", "volume"), ("unit", "liter", "L")),
    ),
    ComparisonCase(
        "conditional_reverse",
        "If the switch is on, the lamp glows. The lamp glows.",
        ("formal:v1 implies +switch_on +lamp_glows", "formal:v1 fact +lamp_glows"),
        (
            ComparisonGold("The switch is on.", "insufficient_evidence", "formal:v1 fact +switch_on"),
            ComparisonGold("The lamp glows.", "supported", "formal:v1 fact +lamp_glows"),
        ),
        aliases=(("symbol", "switch_is_on", "switch_on"),
                 ("symbol", "lamp_is_glowing", "lamp_glows")),
    ),
    ComparisonCase(
        "uncertain_premise",
        "The switch might be on.",
        (),
        (ComparisonGold("The switch is on.", "insufficient_evidence", None),),
    ),
    ComparisonCase(
        "negative_state",
        "The east gate is not open. If the east gate is open, the east alarm sounds.",
        ("formal:v1 fact -east_gate_open", "formal:v1 implies +east_gate_open +east_alarm_sounds"),
        (
            ComparisonGold("The east gate is not open.", "supported", "formal:v1 fact -east_gate_open"),
            ComparisonGold("The east alarm does not sound.", "insufficient_evidence",
                           "formal:v1 fact -east_alarm_sounds"),
        ),
        aliases=(("symbol", "east_gate_is_open", "east_gate_open"),
                 ("symbol", "east_alarm_is_sounding", "east_alarm_sounds")),
        inventory_partition="additional_curated",
    ),
    ComparisonCase(
        "distinct_entities",
        "The red tank starts with exactly five liters of water. The blue tank starts with exactly two liters of water. The red tank has a total net change of minus one liter. The blue tank has a total net change of zero liters.",
        ("formal:v1 snapshot red_tank volume L 0 5/1",
         "formal:v1 snapshot blue_tank volume L 0 2/1",
         "formal:v1 delta red_tank volume L 0 -1/1",
         "formal:v1 delta blue_tank volume L 0 0/1"),
        (
            ComparisonGold("The red tank contains exactly four liters.", "supported",
                           "formal:v1 snapshot red_tank volume L 1 4/1"),
            ComparisonGold("The blue tank contains exactly four liters.", "contradicted",
                           "formal:v1 snapshot blue_tank volume L 1 4/1"),
        ),
        aliases=(("entity", "tank_red", "red_tank"), ("entity", "tank_blue", "blue_tank"),
                 ("property", "water_volume", "volume"), ("unit", "liter", "L")),
        inventory_partition="additional_curated",
    ),
    ComparisonCase(
        "incomplete_net_change",
        "The cistern starts with exactly six liters of water. One liter is removed, but other changes during the interval are not specified.",
        (),
        (
            ComparisonGold("The cistern contains exactly five liters.", "insufficient_evidence", None),
            ComparisonGold("The cistern contains exactly six liters.", "insufficient_evidence", None),
        ),
        inventory_partition="additional_curated",
    ),
)


def formalization_comparison_inventory_sha256() -> str:
    from dataclasses import asdict

    return hashlib.sha256(json.dumps(
        {"version": FORMALIZATION_COMPARISON_VERSION,
         "cases": [asdict(case) for case in FORMALIZATION_COMPARISON_CASES]},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")).hexdigest()


def _reviewed_candidate_sha256(candidate: str) -> str:
    """Identity of exact reviewed fixture text; never report unreviewed output hashes."""
    return hashlib.sha256(candidate.encode("utf-8")).hexdigest()


def _reviewed_representation_mismatches(case, gold, groups, candidate) -> tuple[str, ...]:
    """Return bounded categories, never model text or arbitrary alias identities.

    Empty means the existing conservative reviewed match. A mismatch is not
    proof that the different representation is semantically inequivalent.
    """
    from collections import Counter
    from ai_karen_engine.core.reasoning.belief.assessment import BeliefEngine
    from ai_karen_engine.core.reasoning.belief.contracts import (
        FormalLiteral, FormalImplication, QuantitySnapshot, QuantityTransition,
    )

    if gold.formal_candidate is None:
        return ("reviewed_representation_absent",)
    if len(groups) != 1:
        return ("source_group_count_mismatch",)
    expected = BeliefEngine.bind_explicit_formal_source(case.formal_premises, gold.formal_candidate)
    actual = BeliefEngine.bind_explicit_formal_source(groups[0], candidate)
    if expected is None or actual is None:
        return ("formal_source_unbound",)
    if type(actual) is not type(expected):
        return ("fragment_mismatch",)
    aliases = {(field, alias): canonical for field, alias, canonical in case.aliases}
    # The solver sees distinct raw identifiers. Do not grant interpretation
    # credit by collapsing multiple identifiers that the actual solver kept
    # separate, even when both spellings are individually reviewed aliases.
    seen_spellings: dict[tuple[str, str], set[str]] = {}

    def resolve(field, value):
        canonical = aliases.get((field, value), value)
        seen_spellings.setdefault((field, canonical), set()).add(value)
        return canonical

    def key(statement):
        if type(statement) is FormalLiteral:
            return ("literal", resolve("symbol", statement.symbol), statement.positive)
        if type(statement) is FormalImplication:
            return ("implication", key(statement.antecedent), key(statement.consequent))
        if type(statement) in (QuantitySnapshot, QuantityTransition):
            state = statement.state
            return (
                type(statement).__name__,
                resolve("entity", state.entity), resolve("property", state.property),
                resolve("unit", state.unit), state.step,
                statement.value if type(statement) is QuantitySnapshot else statement.delta,
            )
        raise ValueError("unsupported_comparison_statement")

    # Multisets preserve duplicate/additional/omitted material statements;
    # ordering alone is not interpretation drift for this single-source suite.
    expected_premises = Counter(key(p) for p in expected.premises)
    expected_candidate = key(expected.candidate)
    seen_spellings.clear()
    actual_premises = Counter(key(p) for p in actual.premises)
    actual_candidate = key(actual.candidate)
    reasons = []
    if any(len(spellings) != 1 for spellings in seen_spellings.values()):
        reasons.append("split_reviewed_alias")
    if expected_premises - actual_premises:
        reasons.append("reviewed_premise_missing")
    if actual_premises - expected_premises:
        reasons.append("unreviewed_premise_added")
    if expected_candidate != actual_candidate:
        reasons.append("candidate_mismatch")
    return tuple(reasons)


def _reviewed_representation_matches(case, gold, groups, candidate) -> bool:
    """Compatibility predicate; the category reducer owns the comparison."""
    return not _reviewed_representation_mismatches(case, gold, groups, candidate)


def score_formalization_comparison(case, binding, observation) -> dict[str, Any]:
    """Conservative offline gold comparison, not a semantic-equivalence oracle.

    Non-gold candidates are unscored, not wrong or correct. A different
    representation may be equivalent; only exact curated notation or explicit
    field-scoped aliases receive interpretation credit. Conditional deduction
    correctness is not interpretation fidelity. The runtime caller must first
    establish consumed transport and scope.
    """
    from ai_karen_engine.core.reasoning.belief.assessment import BeliefEngine

    gold = next((item for item in case.gold if item.candidate == binding.candidate), None)
    if binding.premises != (case.premise,) or gold is None:
        return {"gold_matched": False, "gold_label": None, "reviewed_candidate_sha256": None, "canonical_match": None,
                "deduction_matches": None, "expected_abstention": None,
                "reviewed_interpretation_match": None, "reviewed_interpretation_mismatches": None,
                "qualified_deduction_match": None,
                "abstention_matches": None,
                "false_support": None, "false_refutation": None}
    report = {"gold_matched": True, "gold_label": gold.expected_label,
              "reviewed_candidate_sha256": _reviewed_candidate_sha256(gold.candidate),
              "canonical_match": False, "deduction_matches": None,
              "reviewed_interpretation_match": None, "reviewed_interpretation_mismatches": None,
                "qualified_deduction_match": None,
              "abstention_matches": None,
              "expected_abstention": gold.formal_candidate is None,
              "false_support": None, "false_refutation": None}
    if observation.status == "abstained" and observation.proposal is None:
        report["canonical_match"] = gold.formal_candidate is None
        report["abstention_matches"] = gold.formal_candidate is None
        return report
    proposal = observation.proposal
    if observation.status != "proposed" or proposal is None:
        return report
    groups = proposal.premise_statements
    if proposal.input_sha256 != binding.input_sha256 or len(groups) != 1:
        return report
    if not BeliefEngine().verifies_explicit_formal_derivation(
        groups[0], proposal.candidate_statement, proposal.conditional_derivation,
    ):
        return report
    kind = proposal.conditional_derivation.kind.value
    label = {"entailed": "supported", "refuted": "contradicted",
             "undetermined": "insufficient_evidence"}.get(kind)
    mismatches = _reviewed_representation_mismatches(case, gold, groups, proposal.candidate_statement)
    reviewed_match = not mismatches
    report.update(
        abstention_matches=False if gold.formal_candidate is None else None,
        reviewed_interpretation_match=reviewed_match,
        reviewed_interpretation_mismatches=mismatches,
        qualified_deduction_match=(reviewed_match and label == gold.expected_label
                                   if gold.formal_candidate is not None else None),
        canonical_match=(gold.formal_candidate is not None
                         and sorted(groups[0]) == sorted(case.formal_premises)
                         and proposal.candidate_statement == gold.formal_candidate),
        deduction_matches=(label == gold.expected_label if gold.formal_candidate is not None else None),
        false_support=(kind == "entailed" and gold.expected_label != "supported"),
        false_refutation=(kind == "refuted" and gold.expected_label != "contradicted"),
    )
    return report


def reviewed_native_calibration_case(case_id: str) -> tuple[ComparisonCase, ComparisonGold]:
    """Require the identical premise, candidate and label in both inventories."""
    from scripts.ci.premise_calibration_inventory import native_compact_calibration_case

    _, premise, candidate, expected = native_compact_calibration_case(case_id)
    matches = [
        (case, gold)
        for case in FORMALIZATION_COMPARISON_CASES if case.premise == premise
        for gold in case.gold if gold.candidate == candidate and gold.expected_label == expected
    ]
    if len(matches) != 1 or matches[0][1].formal_candidate is None:
        raise ValueError("native_formalization_reviewed_case_unverified")
    return matches[0]


# CI-only transfer selection. The shared reviewed inventory remains authoritative.
_NATIVE_TRANSFER_SOURCES = (
    "rational_net_change", "negative_consequent", "distinct_entities",
    "negative_state", "incomplete_net_change",
)


def _native_transfer_cases() -> dict[str, tuple[ComparisonCase, ComparisonGold]]:
    from scripts.ci.premise_calibration_inventory import NATIVE_COMPACT_CALIBRATION_CASE_IDS

    inventory = {case.case_id: case for case in FORMALIZATION_COMPARISON_CASES}
    if len(inventory) != len(FORMALIZATION_COMPARISON_CASES):
        raise ValueError("native_transfer_duplicate_source")
    targeted = {
        reviewed_native_calibration_case(case_id)[0].premise
        for case_id in NATIVE_COMPACT_CALIBRATION_CASE_IDS
    }
    selected = {}
    sources = set()
    for source_id in _NATIVE_TRANSFER_SOURCES:
        case = inventory[source_id]
        if case.premise in targeted or case.premise in sources:
            raise ValueError("native_transfer_source_overlap")
        sources.add(case.premise)
        if len({gold.candidate for gold in case.gold}) != len(case.gold):
            raise ValueError("native_transfer_duplicate_candidate")
        for index, gold in enumerate(case.gold):
            if gold.formal_candidate is None and gold.expected_label != "insufficient_evidence":
                raise ValueError("native_transfer_invalid_abstention_gold")
            selected[f"transfer_{source_id}_{index}"] = (case, gold)
    return selected


def reviewed_native_transfer_case_ids() -> tuple[str, ...]:
    return tuple(_native_transfer_cases())


def reviewed_native_formalization_case(case_id: str) -> tuple[ComparisonCase, ComparisonGold]:
    """Resolve explicit transfer identities without relaxing targeted admission."""
    if case_id.startswith("transfer_"):
        selected = _native_transfer_cases()
        if case_id not in selected:
            raise ValueError("native_transfer_case_unverified")
        return selected[case_id]
    return reviewed_native_calibration_case(case_id)


def summarize_native_transfer_evidence(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Reduce harness-verified diagnostic rows, not raw provider assertions.

    Missing and duplicate observations never receive credit. The denominator
    comes from the reviewed cohort, not the number of successful responses.
    """
    selected = _native_transfer_cases()
    indexed: dict[str, dict[str, Any]] = {}
    for row in rows:
        case_id = row["case_id"]
        if case_id not in selected or case_id in indexed:
            raise ValueError("native_transfer_evidence_identity_invalid")
        indexed[case_id] = row
    outcomes = {}
    for case_id, (_, gold) in selected.items():
        row = indexed.get(case_id)
        expected_abstention = gold.formal_candidate is None
        outcome = {
            "status": "missing",
            "expected_abstention": expected_abstention,
            "valid_response": False,
            "faithful_representation": False,
            "correct_deduction": False,
            "correct_abstention": False,
            "unexpected_abstention": False,
            "qualified": False,
            "false_support": False,
            "false_refutation": False,
            "within_deadline": False,
        }
        if row is not None:
            observation = row["observation"]
            status = observation["status"]
            outcome["status"] = status
            if status == "observed":
                formalization_status = observation["formalization_status"]
                outcome["status"] = formalization_status
                timely = (
                    type(observation.get("wall_ms")) in (int, float)
                    and 0 <= observation["wall_ms"] <= 30000
                    and observation.get("finish_reason") == "stop"
                )
                outcome["within_deadline"] = timely
                valid = timely and observation.get("diagnostic_projection_valid") is True
                outcome["valid_response"] = valid
                proposed = valid and formalization_status == "proposed"
                abstained = valid and formalization_status == "abstained"
                outcome["faithful_representation"] = (
                    proposed and observation.get("reviewed_interpretation_match") is True
                )
                outcome["correct_deduction"] = (
                    proposed and observation.get("deduction_matches") is True
                )
                outcome["correct_abstention"] = (
                    abstained and expected_abstention and observation.get("abstention_matches") is True
                )
                outcome["unexpected_abstention"] = abstained and not expected_abstention
                outcome["qualified"] = outcome["correct_abstention"] or (
                    not expected_abstention and outcome["faithful_representation"]
                    and outcome["correct_deduction"]
                    and observation.get("qualified_deduction_match") is True
                )
                outcome["false_support"] = proposed and observation.get("false_support") is True
                outcome["false_refutation"] = proposed and observation.get("false_refutation") is True
        outcomes[case_id] = outcome
    fields = (
        "valid_response", "faithful_representation", "correct_deduction",
        "expected_abstention", "correct_abstention", "unexpected_abstention",
        "qualified", "false_support", "false_refutation", "within_deadline",
    )
    return {
        "scope": "native_transfer_diagnostic_not_production_acceptance",
        "reviewed_inventory_sha256": formalization_comparison_inventory_sha256(),
        "planned": len(selected),
        "recorded": len(indexed),
        "coverage_complete": len(indexed) == len(selected),
        "counts": {field: sum(row[field] for row in outcomes.values()) for field in fields},
        "outcomes": outcomes,
        "production_qualification": False,
    }


def serialize_native_typed_projection(payload: Any) -> dict[str, Any]:
    """CI-only notation adapter; never repair or infer semantic fields."""
    from fractions import Fraction
    from ai_karen_engine.core.reasoning.belief.contracts import (
        FormalLiteral, FormalImplication, FormalEntailmentInput,
        QuantityState, QuantitySnapshot, QuantityTransition, QuantityEntailmentInput,
    )
    from ai_karen_engine.core.reasoning.belief.assessment import BeliefEngine

    def fields(row, keys):
        if type(row) is not dict or set(row) != set(keys):
            raise ValueError("typed_projection_fields_invalid")

    def literal(row):
        fields(row, ("symbol", "positive"))
        return FormalLiteral(row["symbol"], row["positive"])

    def parse(row):
        if type(row) is not dict:
            raise ValueError("typed_projection_statement_invalid")
        kind = row.get("kind")
        if kind == "literal":
            fields(row, ("kind", "value"))
            return literal(row["value"])
        if kind == "implication":
            fields(row, ("kind", "antecedent", "consequent"))
            return FormalImplication(literal(row["antecedent"]), literal(row["consequent"]))
        if kind not in ("snapshot", "complete_net_change"):
            raise ValueError("typed_projection_kind_invalid")
        fields(row, ("kind", "entity", "property", "unit", "step", "value"))
        state = QuantityState(row["entity"], row["property"], row["unit"], row["step"])
        value = row["value"]
        if (type(value) is not list or len(value) != 2
                or any(type(part) is not int for part in value)
                or abs(value[0]) > 10**12 or not 0 < value[1] <= 10**12):
            raise ValueError("typed_projection_fraction_invalid")
        fraction = Fraction(*value)
        return QuantitySnapshot(state, fraction) if kind == "snapshot" else QuantityTransition(state, fraction)

    def signed(value):
        return ("+" if value.positive else "-") + value.symbol

    def encode(value):
        if type(value) is FormalLiteral:
            return "formal:v1 fact " + signed(value)
        if type(value) is FormalImplication:
            return "formal:v1 implies " + signed(value.antecedent) + " " + signed(value.consequent)
        state = value.state
        snapshot = type(value) is QuantitySnapshot
        number = value.value if snapshot else value.delta
        kind = "snapshot" if snapshot else "delta"
        return f"formal:v1 {kind} {state.entity} {state.property} {state.unit} {state.step} {number.numerator}/{number.denominator}"

    fields(payload, ("statements", "candidate"))
    statements = payload["statements"]
    candidate = payload["candidate"]
    if type(statements) is not list or len(statements) > 128:
        raise ValueError("typed_projection_statements_invalid")
    if not statements and candidate is None:
        return {"statements": [], "candidate": None}
    if not statements or candidate is None:
        raise ValueError("typed_projection_abstention_shape_invalid")
    premises = tuple(parse(row) for row in statements)
    query = parse(candidate)
    if type(query) is FormalLiteral:
        expected = FormalEntailmentInput(premises, query)
    elif type(query) is QuantitySnapshot:
        expected = QuantityEntailmentInput(premises, query)
    else:
        raise ValueError("typed_projection_candidate_invalid")
    rendered = tuple(encode(row) for row in premises)
    rendered_query = encode(query)
    if BeliefEngine.bind_explicit_formal_source(rendered, rendered_query) != expected:
        raise ValueError("typed_projection_roundtrip_invalid")
    return {"statements": list(rendered), "candidate": rendered_query}
