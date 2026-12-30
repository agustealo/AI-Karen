"""Run from the Git root. No third-party dependencies."""
import json
import re
import subprocess
import sys
from pathlib import Path

root = Path.cwd()
ctx = root / "context"
claims = {}


def require(condition, message):
    if not condition:
        raise SystemExit(str(message))


def local(name):
    require(isinstance(name, str) and name and not Path(name).is_absolute(), "Invalid path")
    path = (root / name).resolve()
    require(path.is_relative_to(root) and path.is_file(), f"Missing or external file {name}")
    return path


for number in range(1, 7):
    pages = list(ctx.glob(f"{number:02}-*.md"))
    require(len(pages) == 1, f"Expected one page for {number}")
    body = local(str(pages[0].relative_to(root))).read_text(encoding="utf8")
    require(body.strip() and ("--ready" not in sys.argv or "TBD" not in body), pages[0])

local("AGENTS.md")
issue = "context/current-issues.md"
require(subprocess.run(["git", "check-ignore", "-q", issue]).returncode == 0,
        "Debug file tracked or unprotected")
for record in sorted((ctx / "work").glob("*.json")):
    data = json.loads(local(str(record.relative_to(root))).read_text(encoding="utf8"))
    require(isinstance(data, dict) and data.get("id") == record.stem, record)
    state = data.get("status")
    require(state in ("pending", "in_progress", "review", "blocked", "completed"), record)
    for key in ("owner", "reuse", "next"):
        value = data.get(key)
        require(isinstance(value, str) and value.strip() and "TBD" not in value, key)
    local(data.get("spec"))
    writes = data.get("writes")
    require(isinstance(writes, list) and writes, record)
    for name in writes:
        path = local(name)
        if state in ("in_progress", "review", "blocked"):
            require(path not in claims, f"Overlap {name} with {claims.get(path)}")
            claims[path] = record.stem
    if state == "completed":
        require(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", str(data.get("revision"))), record)
        checks = data.get("checks")
        require(isinstance(checks, list) and checks and all(
            isinstance(c, dict) and c.get("result") == "PASS" and
            all(isinstance(c.get(k), str) and c[k].strip() for k in ("command", "receipt"))
            for c in checks), "Each check needs command, PASS result and receipt")
print("Context structure OK")
