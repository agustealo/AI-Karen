"""Private baseline capture is evidence, not release certification."""
from __future__ import annotations

import copy
import json
import os

import pytest
from fastapi import FastAPI

from ai_karen_engine.server.openapi_baseline import (
    capture_candidate, read_candidate, verify_candidate, write_candidate,
)


REVISION = "a" * 40


def _app():
    app = FastAPI()

    @app.get("/example")
    async def example():
        return {"result": True}

    return app


def _capture(app):
    return capture_candidate(app, revision=REVISION, profile="local-test")


def test_candidate_is_deterministic_and_detached():
    app = _app()
    first = _capture(app)
    assert first == _capture(app)
    payload = verify_candidate(first)
    assert payload["classification"] == "internal_observed_candidate"
    assert payload["provenance"]["revision_attestation"] == "operator_declared_not_verified"
    assert payload["provenance"]["lifespan_executed"] is False
    assert not payload["census_has_conflicts"]
    app.openapi()["info"]["title"] = "Changed"
    second = _capture(app)
    assert first["payload"]["openapi_sha256"] != second["payload"]["openapi_sha256"]
    assert verify_candidate(first)["openapi"]["info"]["title"] != "Changed"


def test_mutated_candidate_is_rejected():
    bundle = _capture(_app())
    altered = copy.deepcopy(bundle)
    altered["payload"]["openapi"]["info"]["title"] = "Modified"
    with pytest.raises(ValueError, match="integrity"):
        verify_candidate(altered)


def test_candidate_private_exclusive_write(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    path = directory / "candidate.json"
    bundle = _capture(_app())
    write_candidate(path, bundle)
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert read_candidate(path) == verify_candidate(bundle)
    original = path.read_bytes()
    with pytest.raises(FileExistsError):
        write_candidate(path, bundle)
    assert path.read_bytes() == original
    link = directory / "link.json"
    link.symlink_to(path)
    with pytest.raises(FileExistsError):
        write_candidate(link, bundle)
    assert path.read_bytes() == original


def test_shared_directory_rejected(tmp_path):
    directory = tmp_path / "shared"
    directory.mkdir(mode=0o755)
    directory.chmod(0o755)
    with pytest.raises(ValueError, match="private"):
        write_candidate(directory / "candidate.json", _capture(_app()))
    assert not list(directory.iterdir())


def test_duplicate_json_keys_rejected(tmp_path):
    path = tmp_path / "invalid.json"
    path.write_text('{"payload": {}, "payload": {}, "payload_sha256": "x"}')
    with pytest.raises(ValueError, match="Duplicate"):
        read_candidate(path)


def test_conflicting_candidate_is_not_certified():
    app = _app()

    @app.get("/example")
    async def collision():
        return {}

    payload = verify_candidate(_capture(app))
    assert payload["census_has_conflicts"] is True
    assert payload["classification"] == "internal_observed_candidate"


def test_unstable_openapi_generator_is_rejected():
    app = _app()
    spec = copy.deepcopy(app.openapi())
    calls = 0

    def generate():
        nonlocal calls
        calls += 1
        result = copy.deepcopy(spec)
        result["info"]["title"] = str(calls)
        return result

    app.openapi = generate
    with pytest.raises(ValueError, match="changed"):
        _capture(app)


def test_cli_compare_reports_change_not_compatibility(tmp_path, monkeypatch, capsys):
    from ai_karen_engine.server.openapi_baseline import main

    app = _app()
    folder = tmp_path / "private"
    folder.mkdir(mode=0o700)
    first, second = folder / "first.json", folder / "second.json"
    write_candidate(first, _capture(app))
    app.openapi()["info"]["title"] = "private-example-sentinel"
    write_candidate(second, _capture(app))
    monkeypatch.setattr("sys.argv", ["baseline", "compare", str(first), str(second)])
    assert main() == 1
    output = capsys.readouterr().out
    assert "private-example-sentinel" not in output
    assert json.loads(output)["compatibility_assessed"] is False


def test_profile_and_revision_validation():
    app = _app()
    with pytest.raises(ValueError, match="SHA"):
        capture_candidate(app, revision="main", profile="test")
    with pytest.raises(ValueError, match="profile"):
        capture_candidate(app, revision=REVISION, profile="a secret=value")


def test_historical_census_does_not_claim_reference_integrity(monkeypatch):
    from ai_karen_engine.server import openapi_baseline as baseline

    bundle = _capture(_app())
    report = bundle["payload"]["mounted_inventory"]
    report.pop("inventory_format_version", None)
    report.pop("unresolved_reference_routes", None)
    report.pop("unresolved_reference_components", None)
    bundle["payload_sha256"] = baseline._digest(bundle["payload"])

    original = baseline.has_contract_conflicts

    def future_census(value):
        return (original(value) or bool(value["unresolved_reference_routes"])
                or bool(value["unresolved_reference_components"]))

    monkeypatch.setattr(baseline, "has_contract_conflicts", future_census)
    verified = verify_candidate(bundle)
    assert "unresolved_reference_routes" not in verified["mounted_inventory"]


def test_v2_census_with_missing_integrity_fields_is_rejected():
    from ai_karen_engine.server import openapi_baseline as baseline

    bundle = _capture(_app())
    report = bundle["payload"]["mounted_inventory"]
    report["inventory_format_version"] = 2
    report.pop("unresolved_reference_routes", None)
    bundle["payload_sha256"] = baseline._digest(bundle["payload"])
    with pytest.raises(ValueError, match="Incomplete"):
        verify_candidate(bundle)


def test_compare_detects_hidden_route_changes(tmp_path, monkeypatch, capsys):
    from ai_karen_engine.server.openapi_baseline import main

    app = _app()
    folder = tmp_path / "private"
    folder.mkdir(mode=0o700)
    first, second = folder / "first.json", folder / "second.json"
    write_candidate(first, _capture(app))
    @app.get("/hidden", include_in_schema=False)
    async def hidden():
        return {}
    write_candidate(second, _capture(app))
    monkeypatch.setattr("sys.argv", ["baseline", "compare", str(first), str(second)])
    assert main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["document_changed"] is False
    assert result["mounted_inventory_changed"] is True
