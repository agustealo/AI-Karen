"""Revision refusals must stay fail-closed and become diagnosable.

The gate code is unchanged — a caller can still only see
``calibration_revision_unverified``. What changes is that the refusal now names
the observation site and the underlying error type, because the previous
``raise ... from None`` discarded both and made a hosted failure read as one
opaque code that had to be guessed at twice.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import pytest

PROOF_PATH = (
    Path(__file__).resolve().parents[3]
    / "scripts"
    / "ci"
    / "verification_strategy_pair_live_proof.py"
)


def _proof():
    spec = importlib.util.spec_from_file_location("proof_diagnostics_probe", PROOF_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_refusal_keeps_the_gate_code_and_names_the_site(capsys) -> None:
    proof = _proof()

    with pytest.raises(proof.LiveStrategyProofError) as raised:
        proof._revision_evidence_failure("running_inventory", ValueError("boom"))

    assert str(raised.value) == "calibration_revision_unverified"
    payload = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert payload["error_code"] == "calibration_revision_unverified"
    assert payload["observation_site"] == "running_inventory"
    assert payload["underlying_error_type"] == "ValueError"
    assert payload["underlying_reason"] == "boom"
    assert payload["scope"] == "diagnostic_only_gate_unchanged"


@pytest.mark.parametrize(
    "site",
    [
        "installed_inventory_after",
        "installed_corroboration",
        "calibration_registration_drift",
        "running_inventory",
        "running_corroboration",
    ],
)
def test_every_revision_failure_path_is_instrumented(site) -> None:
    source = PROOF_PATH.read_text(encoding="utf-8")

    assert f'"{site}"' in source


def test_no_revision_refusal_discards_its_cause() -> None:
    source = PROOF_PATH.read_text(encoding="utf-8")

    assert '_revision_evidence_failure(' in source
    # The bare form that hid every cause; the helper is the only exit now.
    assert 'except OllamaRevisionEvidenceError:\n        raise LiveStrategyProofError(' not in source
    assert 'except Exception:\n                raise LiveStrategyProofError("calibration_revision_unverified")' not in source
