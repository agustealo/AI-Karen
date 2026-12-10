"""Keep tracked repository roots owned and stop displaced document references."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Conventional entry points and explicitly owned top-level directories.
ROOT_FILES = frozenset({
    ".coveragerc", ".dockerignore", ".env.example", ".env.local.example",
    ".env.production.example", ".gitignore", ".pre-commit-config.yaml",
    "Dockerfile", "LICENSE", "LICENSE-commercial.txt", "README.md",
    "conftest.py", "docker-compose.yml", "pytest.ini", "requirements.txt",
    "run_karen.sh",
})
ROOT_DIRECTORIES = frozenset({
    ".github", "config_assets", "deploy", "docs", "free_plugins", "labs",
    "models", "requirements", "scripts", "src", "supabase", "tests",
})
# Existing migration debt, NOT authorization for new files or runtime owners.
# Remove each exception in the same change that retires or relocates it.
DEBT_FILES = frozenset({
    "create_chat_runtime.sql", "create_core_tables.sql",
    "create_memory_items.sql", "create_memory_tables.sql", "create_privacy.sql",
    "create_rls_policies.sql", "create_first_admin.py", "model_registry.json",
})
DEBT_DIRECTORIES = frozenset({"docker", "server", "tools"})

RELOCATED_DOCUMENTS = {
    "CORE-SPLIT-2-DEV-SHEET.md": "docs/archive/runtime-refactor/CORE-SPLIT-2-DEV-SHEET.md",
    "Consumer_Readiness_Mandate.md": "docs/acceptance/Consumer_Readiness_Mandate.md",
    "WEBUI_COLLAPSE_PLAN.md": "docs/workstreams/WEBUI_COLLAPSE_PLAN.md",
}


def _unexpected_roots(paths: list[str]) -> set[str]:
    unexpected = set()
    for path in paths:
        root, separator, _ = path.partition("/")
        allowed = (
            ROOT_DIRECTORIES | DEBT_DIRECTORIES if separator
            else ROOT_FILES | DEBT_FILES
        )
        if root not in allowed:
            unexpected.add(root + separator)
    return unexpected


def test_root_contract_rejects_unowned_entries_and_wrong_entry_types() -> None:
    assert _unexpected_roots([
        "README.md", "docs/guide.md", "create_privacy.sql", "server/app.py",
    ]) == set()
    assert _unexpected_roots([
        "scratch.sql", "report.md", "new_package/module.py",
        "README.md/nested", "docs", ".unexpected",
    ]) == {
        "scratch.sql", "report.md", "new_package/", "README.md/", "docs",
        ".unexpected",
    }


def test_tracked_root_entries_have_explicit_owners() -> None:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "-z"],
        cwd=REPO_ROOT, check=True, capture_output=True,
    )
    paths = [os.fsdecode(path) for path in result.stdout.split(b"\x00") if path]
    assert paths, "Root contract requires a populated Git checkout"
    unexpected = _unexpected_roots(paths)
    assert not unexpected, (
        "Unowned tracked root entries; use an existing owner or justify an "
        "explicit contract change: " + ", ".join(sorted(unexpected))
    )


def test_relocated_documents_keep_their_owned_paths() -> None:
    for original, destination in RELOCATED_DOCUMENTS.items():
        assert not (REPO_ROOT / original).exists(), original
        assert (REPO_ROOT / destination).is_file(), destination


def test_relocated_document_references_use_owned_paths() -> None:
    # Search tracked text, including code, CI, configs and documentation.
    # This is a conservative literal-reference audit, not a general link checker.
    arguments = ["git", "grep", "-I", "-n", "-F"]
    for original in RELOCATED_DOCUMENTS:
        arguments.extend(["-e", original])
    arguments.extend([
        "--", ".",
        ":(exclude)tests/architecture/test_repository_root_contract.py",
        ":(exclude)docs/development/REPOSITORY_ENGINEERING.md",
    ])
    result = subprocess.run(
        arguments, cwd=REPO_ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    assert result.returncode in (0, 1), result.stderr
    unresolved = []
    for line in result.stdout.splitlines():
        # A repository-root-relative destination is the documented reference form.
        for original, destination in RELOCATED_DOCUMENTS.items():
            if original in line and destination not in line:
                unresolved.append(line)
                break
    assert not unresolved, (
        "Review displaced document references before merging:\n"
        + "\n".join(unresolved)
    )
