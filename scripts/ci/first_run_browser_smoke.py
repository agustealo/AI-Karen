"""Opt-in browser bootstrap proof inside the existing disposable first-boot stack."""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
import uuid

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "src/ui_launchers/Karen-AI-Theme"
TITLE = "KUX-FIRST-RUN: recover a committed bootstrap with a withheld response"


def verify_report(report):
    stats = report.get("stats", {})
    if report.get("errors") != [] or stats.get("expected") != 1 or any(
        stats.get(key) != 0 for key in ("unexpected", "skipped", "flaky")
    ):
        raise RuntimeError("Exactly one passing first-run browser scenario required")
    observed = []

    def collect(suites):
        for suite in suites:
            for spec in suite.get("specs", []):
                for test in spec.get("tests", []):
                    observed.append((
                        spec.get("title"), test.get("status"), test.get("expectedStatus"),
                        test.get("projectName"), [r.get("status") for r in test.get("results", [])],
                    ))
            collect(suite.get("suites", []))

    collect(report.get("suites", []))
    if observed != [(TITLE, "expected", "passed", "chromium", ["passed"])]:
        raise RuntimeError("Incorrect first-run browser result inventory")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def docker_json(*args):
    return json.loads(subprocess.check_output(["docker", *args], text=True, timeout=30))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-container", required=True)
    parser.add_argument("--network", required=True)
    parser.add_argument("--api-url", required=True)
    args = parser.parse_args()
    if os.environ.get("KAREN_SMOKE_FIRST_RUN_BROWSER_PROOF") != "true":
        raise RuntimeError("Explicit disposable smoke opt-in required")
    prefix = "karen-beta-api-"
    suffix = args.api_container.removeprefix(prefix)
    if not args.api_container.startswith(prefix) or not suffix or args.network != "karen-beta-smoke-" + suffix:
        raise RuntimeError("Mismatched disposable smoke identities")
    origin = urlsplit(args.api_url)
    if (origin.scheme != "http" or origin.hostname != "127.0.0.1" or not origin.port
            or origin.username or origin.password or origin.path not in ("", "/")
            or origin.query or origin.fragment):
        raise RuntimeError("Disposable loopback API origin required")
    inspected = docker_json("inspect", args.api_container)[0]
    networks = inspected["NetworkSettings"]["Networks"]
    bindings = inspected["NetworkSettings"]["Ports"].get("8000/tcp") or []
    if (not inspected["State"]["Running"] or set(networks) != {args.network}
            or len(bindings) != 1 or bindings[0] != {
                "HostIp": "127.0.0.1", "HostPort": str(origin.port)
            }):
        raise RuntimeError("API binding is not the isolated smoke container")
    email = os.environ.get("KAREN_FIRST_RUN_EMAIL", "")
    if not email.endswith("@example.invalid") or not all(
        os.environ.get(key) for key in ("KAREN_FIRST_RUN_PASSWORD", "KAREN_FIRST_RUN_NAME")
    ):
        raise RuntimeError("Disposable fixture credentials required")
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=10,
    ).strip()
    dirty = subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, text=True, timeout=10,
    )
    web_image = docker_json("image", "inspect", "ai-karen-web:beta")[0]
    web_id = web_image.get("Id", "")
    label = "org.opencontainers.image.revision"
    if (not re.fullmatch(r"[0-9a-f]{40}", revision) or dirty
            or (inspected["Config"].get("Labels") or {}).get(label) != revision
            or (web_image["Config"].get("Labels") or {}).get(label) != revision
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", web_id)):
        raise RuntimeError("Production images must match the clean checked-out revision")
    opener = build_opener(ProxyHandler({}), NoRedirect())
    web = "karen-beta-first-run-web-" + uuid.uuid4().hex
    try:
        subprocess.run([
            "docker", "run", "-d", "--pull=never", "--name", web, "--network", args.network,
            "-p", "127.0.0.1::8010", "-e", "WEB_PUBLIC_SCHEME=http",
            "-e", "KAREN_BACKEND_URL=http://" + args.api_container + ":8000",
            web_id,
        ], check=True, stdout=subprocess.DEVNULL, timeout=60)
        web_info = docker_json("inspect", web)[0]
        ports = web_info["NetworkSettings"]["Ports"].get("8010/tcp") or []
        if (web_info["Image"] != web_id
                or set(web_info["NetworkSettings"]["Networks"]) != {args.network}
                or len(ports) != 1 or ports[0]["HostIp"] != "127.0.0.1"):
            raise RuntimeError("Unsafe disposable web binding")
        port = int(ports[0]["HostPort"])
        if not 0 < port <= 65535:
            raise RuntimeError("Invalid disposable web port")
        web_origin = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                with opener.open(web_origin + "/api/auth/first-run", timeout=5) as response:
                    if response.geturl() != web_origin + "/api/auth/first-run":
                        raise RuntimeError("Unexpected readiness redirect")
                    state = json.load(response)
                if state.get("first_run_required") is not True:
                    raise RuntimeError("Browser proof requires an empty installation")
                break
            except (OSError, ValueError):
                time.sleep(2)
        else:
            raise RuntimeError("Disposable web readiness unavailable")
        with tempfile.TemporaryDirectory(prefix="kux-first-run-") as directory:
            private = Path(directory)
            report = private / "report.json"
            env = {**os.environ, "CI": "true", "KAREN_BASE_URL": web_origin,
                   "PLAYWRIGHT_JSON_OUTPUT_FILE": str(report), "PLAYWRIGHT_NO_COPY_PROMPT": "1"}
            with (private / "runner.log").open("w", encoding="utf-8") as log:
                result = subprocess.run([
                    "npx", "--no-install", "playwright", "test",
                    "e2e/first-run-recovery-live.spec.ts", "--config=e2e/playwright.config.ts",
                    "--project=chromium", "--reporter=json", "--workers=1", "--retries=0",
                    "--forbid-only", "--output=" + str(private / "artifacts"),
                ], cwd=UI, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=240)
            if result.returncode != 0 or not report.is_file():
                raise RuntimeError("Disposable first-run browser execution failed; private diagnostics suppressed")
            verify_report(json.loads(report.read_text(encoding="utf-8")))
        print("DISPOSABLE FIRST-RUN BROWSER RECOVERY PROOF PASSED")
    finally:
        subprocess.run(["docker", "rm", "-f", web], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False, timeout=30)


if __name__ == "__main__":
    main()
