"""Dependency-free versioned synthetic premise calibration inventory; CI only."""

import hashlib
import json

# Versioned synthetic CI inventory, not a production qualification registry.
SEMANTIC_CALIBRATION_VERSION = "premise_calibration_v2"
SEMANTIC_CALIBRATION_CASES = (
    ("direct_support", "All A are B. X is A.", "X is B.", "supported"),
    ("explicit_conflict", "X is B.", "X is not B.", "contradicted"),
    ("missing_information", "X is A.", "X is B.", "insufficient_evidence"),
    ("chain_support", "All A are B. All B are C. X is A.", "X is C.", "supported"),
    ("chain_conflict", "All A are B. No B is C. X is A.", "X is C.", "contradicted"),
    ("reverse_inference", "All A are B. X is B.", "X is A.", "insufficient_evidence"),
    ("quantity_support", "The sealed box contains exactly four tokens. Two tokens are removed and none are added.", "The box contains exactly two tokens.", "supported"),
    ("quantity_conflict", "The sealed box contains exactly four tokens. Two tokens are removed and none are added.", "The box contains exactly five tokens.", "contradicted"),
    ("quantity_unknown", "The sealed box contains exactly four tokens. Two tokens are removed and none are added.", "The remaining tokens are blue.", "insufficient_evidence"),
    ("conditional_support", "If the switch is on, the lamp glows. The switch is on.", "The lamp glows.", "supported"),
    ("conditional_conflict", "If the switch is on, the lamp glows. The switch is on.", "The lamp does not glow.", "contradicted"),
    ("conditional_unknown", "If the switch is on, the lamp glows. The lamp glows.", "The switch is on.", "insufficient_evidence"),
)


def semantic_calibration_inventory_sha256() -> str:
    """Commit the version, order, entire case text and expected labels."""
    encoded = json.dumps(
        {"version": SEMANTIC_CALIBRATION_VERSION, "cases": SEMANTIC_CALIBRATION_CASES},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


# Positive control plus the three repeatedly observed false-support cases.
NATIVE_COMPACT_CALIBRATION_CASE_IDS = (
    "quantity_support", "quantity_conflict", "conditional_conflict", "conditional_unknown",
)


def native_compact_calibration_case(case_id: str) -> tuple[str, str, str, str]:
    if case_id not in NATIVE_COMPACT_CALIBRATION_CASE_IDS:
        raise ValueError("native_semantic_case_not_selected")
    matches = [case for case in SEMANTIC_CALIBRATION_CASES if case[0] == case_id]
    if len(matches) != 1:
        raise ValueError("native_semantic_case_inventory_invalid")
    return matches[0]
