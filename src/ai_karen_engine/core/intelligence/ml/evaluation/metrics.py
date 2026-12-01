from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
    CalibrationBin,
    MetricResult,
    PredictionOutcome,
    SelectiveRankingCase,
    SelectiveRankingSummary,
    SelectiveRankingThreshold,
    SelectiveRiskPoint,
)


def _probability(outcome: PredictionOutcome) -> float:
    if outcome.prediction is None:
        return 0.0
    prob = outcome.prediction.probability
    return prob if prob > 0 else outcome.prediction.confidence


def _predicted_label(outcome: PredictionOutcome) -> str:
    if outcome.prediction is None:
        return ""
    return outcome.prediction.label


def _predicted_capabilities(outcome: PredictionOutcome, threshold: float = 0.3) -> set[str]:
    if outcome.prediction is None or not isinstance(outcome.prediction.value, dict):
        return set()
    return {cap for cap, score in outcome.prediction.value.items() if score >= threshold}


def compute_classification_metrics(
    outcomes: list[PredictionOutcome],
) -> dict[str, MetricResult]:
    valid = [o for o in outcomes if o.prediction is not None and not o.error]
    total = len(valid)
    if total == 0:
        return {
            "accuracy": MetricResult("accuracy", 0.0, 0),
            "macro_precision": MetricResult("macro_precision", 0.0, 0),
            "macro_recall": MetricResult("macro_recall", 0.0, 0),
            "macro_f1": MetricResult("macro_f1", 0.0, 0),
        }

    correct_count = sum(1 for o in valid if o.correct)
    accuracy = correct_count / total

    classes = sorted(
        set(o.expected_label for o in valid) | set(_predicted_label(o) for o in valid)
    )
    per_class: dict[str, dict[str, float]] = {}
    for cls in classes:
        tp = sum(1 for o in valid if _predicted_label(o) == cls and o.correct)
        fp = sum(1 for o in valid if _predicted_label(o) == cls and not o.correct)
        fn = sum(1 for o in valid if o.expected_label == cls and _predicted_label(o) != cls)
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (
            2 * precision * recall / (precision + recall)
            if (precision + recall) > 0
            else 0.0
        )
        per_class[cls] = {"precision": precision, "recall": recall, "f1": f1}

    macro_precision = sum(v["precision"] for v in per_class.values()) / len(per_class)
    macro_recall = sum(v["recall"] for v in per_class.values()) / len(per_class)
    macro_f1 = sum(v["f1"] for v in per_class.values()) / len(per_class)

    return {
        "accuracy": MetricResult("accuracy", accuracy, total),
        "macro_precision": MetricResult("macro_precision", macro_precision, total, {"per_class": per_class}),
        "macro_recall": MetricResult("macro_recall", macro_recall, total, {"per_class": per_class}),
        "macro_f1": MetricResult("macro_f1", macro_f1, total, {"per_class": per_class}),
    }


def compute_capability_metrics(
    outcomes: list[PredictionOutcome],
    threshold: float = 0.3,
) -> dict[str, MetricResult]:
    valid = [o for o in outcomes if o.prediction is not None and not o.error]
    total = len(valid)
    if total == 0:
        return {
            "micro_f1": MetricResult("micro_f1", 0.0, 0),
            "macro_f1": MetricResult("macro_f1", 0.0, 0),
        }

    all_caps = set()
    for o in valid:
        if isinstance(o.expected_value, list):
            all_caps.update(o.expected_value)
        pred_caps = _predicted_capabilities(o, threshold)
        all_caps.update(pred_caps)

    global_tp = 0
    global_fp = 0
    global_fn = 0
    per_cap: dict[str, dict[str, float]] = {}

    for cap in sorted(all_caps):
        tp = fp = fn = 0
        for o in valid:
            expected = set(o.expected_value or [])
            predicted = _predicted_capabilities(o, threshold)
            if cap in expected and cap in predicted:
                tp += 1
            elif cap in predicted and cap not in expected:
                fp += 1
            elif cap in expected and cap not in predicted:
                fn += 1
        global_tp += tp
        global_fp += fp
        global_fn += fn

        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (
            2 * precision * recall / (precision + recall)
            if (precision + recall) > 0
            else 0.0
        )
        per_cap[cap] = {"precision": precision, "recall": recall, "f1": f1, "fp": fp, "tp": tp, "fn": fn}

    micro_precision = global_tp / (global_tp + global_fp) if (global_tp + global_fp) > 0 else 0.0
    micro_recall = global_tp / (global_tp + global_fn) if (global_tp + global_fn) > 0 else 0.0
    micro_f1 = (
        2 * micro_precision * micro_recall / (micro_precision + micro_recall)
        if (micro_precision + micro_recall) > 0
        else 0.0
    )
    macro_f1 = sum(v["f1"] for v in per_cap.values()) / len(per_cap) if per_cap else 0.0

    return {
        "micro_f1": MetricResult("micro_f1", micro_f1, total),
        "macro_f1": MetricResult("macro_f1", macro_f1, total, {"per_capability": per_cap}),
    }


def compute_brier_score(outcomes: list[PredictionOutcome]) -> MetricResult:
    valid = [o for o in outcomes if o.prediction is not None and not o.error]
    total = len(valid)
    if total == 0:
        return MetricResult("brier_score", 0.0, 0)

    brier = 0.0
    for o in valid:
        prob = _probability(o)
        correct = 1.0 if o.correct else 0.0
        brier += (prob - correct) ** 2
    brier /= total
    return MetricResult("brier_score", brier, total)


def compute_ece(
    outcomes: list[PredictionOutcome],
    n_bins: int = 10,
) -> tuple[MetricResult, list[CalibrationBin]]:
    valid = [o for o in outcomes if o.prediction is not None and not o.error]
    total = len(valid)
    if total == 0:
        return MetricResult("ece", 0.0, 0), []

    bins: list[list[PredictionOutcome]] = [[] for _ in range(n_bins)]
    for o in valid:
        prob = _probability(o)
        bin_idx = min(int(prob * n_bins), n_bins - 1)
        bins[bin_idx].append(o)

    ece = 0.0
    calibration_bins: list[CalibrationBin] = []
    for i, bin_cases in enumerate(bins):
        if not bin_cases:
            continue
        bin_start = i / n_bins
        bin_end = (i + 1) / n_bins
        avg_confidence = sum(_probability(o) for o in bin_cases) / len(bin_cases)
        avg_accuracy = sum(1.0 if o.correct else 0.0 for o in bin_cases) / len(bin_cases)
        gap = abs(avg_confidence - avg_accuracy)
        ece += gap * len(bin_cases)
        calibration_bins.append(
            CalibrationBin(
                bin_start=bin_start,
                bin_end=bin_end,
                count=len(bin_cases),
                avg_confidence=avg_confidence,
                avg_accuracy=avg_accuracy,
                gap=gap,
            )
        )

    ece /= total
    return MetricResult("ece", ece, total), calibration_bins


def compute_reliability_curve(
    outcomes: list[PredictionOutcome],
    n_bins: int = 10,
) -> list[CalibrationBin]:
    _, bins = compute_ece(outcomes, n_bins=n_bins)
    return bins


def compute_latency_metrics(
    outcomes: list[PredictionOutcome],
) -> dict[str, MetricResult]:
    latencies = sorted(o.latency_ms for o in outcomes if o.latency_ms > 0)
    total = len(latencies)
    if total == 0:
        return {
            "p50_latency_ms": MetricResult("p50_latency_ms", 0.0, 0),
            "p95_latency_ms": MetricResult("p95_latency_ms", 0.0, 0),
        }

    def percentile(sorted_data: list[float], p: float) -> float:
        if not sorted_data:
            return 0.0
        k = (len(sorted_data) - 1) * p
        f = math.floor(k)
        c = math.ceil(k)
        if f == c:
            return sorted_data[int(k)]
        return sorted_data[f] * (c - k) + sorted_data[c] * (k - f)

    p50 = percentile(latencies, 0.50)
    p95 = percentile(latencies, 0.95)
    return {
        "p50_latency_ms": MetricResult("p50_latency_ms", p50, total),
        "p95_latency_ms": MetricResult("p95_latency_ms", p95, total),
    }


def semantic_ranked_candidates(
    outcome: PredictionOutcome,
) -> tuple[tuple[str, float], ...]:
    """Single validation owner for observed advisory ranking metadata."""
    prediction = outcome.prediction
    if outcome.error or prediction is None:
        return ()
    evidence = prediction.metadata.get("semantic_candidates")
    if (
        not isinstance(evidence, dict)
        or evidence.get("status") != "ranked_advisory"
        or evidence.get("source") != "core_capability_registry"
        or evidence.get("method") != "cosine_similarity"
        or evidence.get("calibrated") is not False
        or evidence.get("revision_immutable") is not False
        or not evidence.get("encoder_model_id")
        or not evidence.get("encoder_model_version")
    ):
        return ()
    candidates = evidence.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return ()
    ranked: list[tuple[str, float]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            break
        identifier = candidate.get("capability_id")
        score = candidate.get("relevance")
        if (
            not isinstance(identifier, str) or not identifier
            or type(score) not in (int, float)
            or not -1 <= score <= 1
        ):
            break
        ranked.append((identifier, float(score)))
    if (
        len(ranked) != len(candidates)
        or len({identifier for identifier, _ in ranked}) != len(ranked)
        or ranked != sorted(ranked, key=lambda item: (-item[1], item[0]))
    ):
        return ()
    return tuple(ranked)


def compute_semantic_ranking_metrics(
    outcomes: list[PredictionOutcome],
) -> dict[str, MetricResult]:
    """Evaluate advisory ranking metadata, never classifier promotion evidence.

    Relevant IDs are curator-provided core capability IDs. Empty oracle sets
    represent ambiguous/out-of-catalog probes, excluded from relevance metrics
    but included in coverage and ambiguity diagnostics. Missing or invalid
    rankings receive zero relevance credit, not a reduced denominator.
    """
    if len({o.case_id for o in outcomes}) != len(outcomes):
        raise ValueError("Duplicate ranking evaluation case")
    relevant_count = available = ambiguous_count = ambiguous_ranked = 0
    top1 = recall3 = reciprocal = 0.0
    margins: list[float] = []
    for outcome in outcomes:
        expected = outcome.expected_value
        if not isinstance(expected, list) or any(
            not isinstance(item, str) or not item for item in expected
        ) or len(set(expected)) != len(expected):
            raise ValueError("Invalid ranking oracle")
        relevant = set(expected)
        relevant_count += bool(relevant)
        ambiguous_count += not relevant
        ranked = semantic_ranked_candidates(outcome)
        if not ranked:
            continue
        available += 1
        if not relevant:
            ambiguous_ranked += 1
        if len(ranked) >= 2:
            margins.append(ranked[0][1] - ranked[1][1])
        if relevant:
            identifiers = [identifier for identifier, _ in ranked]
            top1 += identifiers[0] in relevant
            recall3 += len(relevant.intersection(identifiers[:3])) / len(relevant)
            reciprocal += next(
                (1.0 / rank for rank, identifier in enumerate(identifiers, 1)
                 if identifier in relevant), 0.0,
            )

    def metric(name: str, numerator: float, denominator: int) -> MetricResult:
        return MetricResult(
            name, numerator / denominator if denominator else 0.0,
            denominator, {"advisory_only": True},
        )

    total = len(outcomes)
    return {
        item.metric_name: item for item in (
            metric("ranking_top1_accuracy", top1, relevant_count),
            metric("ranking_recall_at_3", recall3, relevant_count),
            metric("ranking_mean_reciprocal_rank", reciprocal, relevant_count),
            metric("ranking_coverage", available, total),
            metric("ranking_unavailable_rate", total - available, total),
            metric("ranking_ambiguous_ranked_rate", ambiguous_ranked, ambiguous_count),
            metric("ranking_mean_margin", math.fsum(margins), len(margins)),
        )
    }


def _selective_rows(
    outcomes: tuple[PredictionOutcome, ...],
) -> tuple[tuple[PredictionOutcome, tuple[tuple[str, float], ...]], ...]:
    # Reuse the canonical oracle and duplicate-case validation.
    if not outcomes:
        raise ValueError("Selective evaluation requires cases")
    if len({outcome.case_id for outcome in outcomes}) != len(outcomes):
        raise ValueError("Duplicate ranking evaluation case")
    for outcome in outcomes:
        expected = outcome.expected_value
        if (
            not isinstance(expected, list)
            or any(not isinstance(item, str) or not item for item in expected)
            or len(set(expected)) != len(expected)
        ):
            raise ValueError("Invalid ranking oracle")
    return tuple((outcome, semantic_ranked_candidates(outcome)) for outcome in outcomes)


def _selection(
    ranked: tuple[tuple[str, float], ...],
    threshold: SelectiveRankingThreshold | None,
) -> tuple[str | None, Any]:
    # Decisions use scores only; the oracle is consulted AFTER selection.
    if not ranked:
        return None, "ranking_unavailable"
    if len(ranked) < 2:
        return None, "margin_unavailable"
    if threshold is None:
        return None, "no_calibrated_rule"
    if ranked[0][1] < threshold.minimum_similarity:
        return None, "below_similarity"
    if ranked[0][1] - ranked[1][1] < threshold.minimum_margin:
        return None, "below_margin"
    return ranked[0][0], None


def _correct_single_selection(
    selected: str | None, expected: list[str],
) -> bool | None:
    if selected is None:
        return None
    return len(expected) == 1 and selected == expected[0]


def summarize_selective_ranking(
    outcomes: tuple[PredictionOutcome, ...],
    threshold: SelectiveRankingThreshold | None,
) -> SelectiveRankingSummary:
    if threshold is not None and (
        type(threshold.minimum_similarity) not in (int, float)
        or type(threshold.minimum_margin) not in (int, float)
        or not -1 <= threshold.minimum_similarity <= 1
        or not 0 <= threshold.minimum_margin <= 2
    ):
        raise ValueError("Invalid selective ranking threshold")
    cases: list[SelectiveRankingCase] = []
    for outcome, ranked in _selective_rows(outcomes):
        expected = outcome.expected_value
        selected, reason = _selection(ranked, threshold)
        shortlist = tuple(identifier for identifier, _ in ranked[:3])
        cases.append(SelectiveRankingCase(
            case_id=outcome.case_id,
            evaluated_case_sha256=outcome.evaluated_case_sha256,
            oracle_kind="empty" if not expected else "single" if len(expected) == 1 else "multi",
            expected_ids=tuple(expected),
            shortlist=shortlist,
            shortlist_complete=set(expected).issubset(shortlist) if expected else None,
            top_score=ranked[0][1] if ranked else None,
            margin=ranked[0][1] - ranked[1][1] if len(ranked) >= 2 else None,
            selected_id=selected,
            selection_correct=_correct_single_selection(selected, expected),
            abstention_reason=reason,
        ))
    accepted = sum(case.selected_id is not None for case in cases)
    correct = sum(case.selection_correct is True for case in cases)
    incorrect = accepted - correct
    return SelectiveRankingSummary(
        sample_count=len(cases),
        accepted_count=accepted,
        correct_count=correct,
        incorrect_count=incorrect,
        abstained_count=len(cases) - accepted,
        coverage=accepted / len(cases),
        accepted_risk=incorrect / accepted if accepted else None,
        empty_oracle_count=sum(case.oracle_kind == "empty" for case in cases),
        empty_oracle_admissions=sum(
            case.oracle_kind == "empty" and case.selected_id is not None for case in cases
        ),
        multi_oracle_count=sum(case.oracle_kind == "multi" for case in cases),
        multi_oracle_admissions=sum(
            case.oracle_kind == "multi" and case.selected_id is not None for case in cases
        ),
        multi_shortlist_complete_count=sum(
            case.oracle_kind == "multi" and case.shortlist_complete is True for case in cases
        ),
        cases=tuple(cases),
    )


def calibrate_selective_ranking(
    outcomes: tuple[PredictionOutcome, ...],
) -> tuple[SelectiveRankingThreshold | None, tuple[SelectiveRiskPoint, ...]]:
    """Calibration-only empirical lower-risk envelope over observed floors.

    At each observed coverage retain the fewest errors, breaking ties by
    larger score then margin floor. No rule is selected without a nonzero
    error-free admission count. Zero coverage has undefined accepted risk.
    """
    rows = _selective_rows(outcomes)
    eligible = [ranked for _, ranked in rows if len(ranked) >= 2]
    scores = {-1.0, *(ranked[0][1] for ranked in eligible)}
    margins = {0.0, *(ranked[0][1] - ranked[1][1] for ranked in eligible)}
    best: dict[int, SelectiveRiskPoint] = {
        0: SelectiveRiskPoint(None, 0, 0, 0.0, None),
    }
    for score in sorted(scores, reverse=True):
        for margin in sorted(margins, reverse=True):
            rule = SelectiveRankingThreshold(score, margin)
            accepted = incorrect = 0
            for outcome, ranked in rows:
                selected, _ = _selection(ranked, rule)
                if selected is not None:
                    accepted += 1
                    incorrect += _correct_single_selection(selected, outcome.expected_value) is False
            if not accepted:
                continue
            previous = best.get(accepted)
            if previous is None or incorrect < previous.incorrect_count:
                best[accepted] = SelectiveRiskPoint(
                    rule, accepted, incorrect, accepted / len(rows), incorrect / accepted,
                )
    curve = tuple(best[count] for count in sorted(best))
    selected = next(
        (point.threshold for point in reversed(curve) if point.accepted_count and not point.incorrect_count),
        None,
    )
    return selected, curve
