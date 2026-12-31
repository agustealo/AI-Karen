"""Contract: no local push can write to `main`.

A branch created from `origin/main` inherits `main` as its upstream, so a GUI push
(GitHub Desktop runs `git push origin <branch>:main`) rewrote `main` with no pull
request and no CI. `main` has no branch protection, so the durable local guard is
the pre-push hook plus not inheriting the upstream.

The hook is exercised with an EMPTY stdin on purpose: for HTTPS remotes this git
build passes no ref list to pre-push, so a stdin-only guard would pass silently
and block nothing. The real signals are the checked-out branch and its upstream.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK = REPO_ROOT / "scripts" / "git" / "hooks" / "pre-push"
INSTALLER = REPO_ROOT / "scripts" / "git" / "install-hooks.sh"


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=check
    )


def make_identity(repo: Path) -> None:
    git(repo, "config", "user.email", "contract@example.invalid")
    git(repo, "config", "user.name", "contract")


def seed_remote(tmp_path: Path) -> tuple[Path, Path]:
    """A bare origin whose `main` exists, plus a clone with one local commit."""
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    make_identity(work)
    (work / "file.txt").write_text("seed\n", encoding="utf8")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "seed")
    git(work, "branch", "-M", "main")
    git(work, "remote", "add", "origin", str(remote))
    git(work, "push", "-q", "--no-verify", "-u", "origin", "main")
    return remote, work


def run_hook(repo: Path) -> subprocess.CompletedProcess:
    """Run the hook exactly as git does on an HTTPS remote: no ref list on stdin."""
    return subprocess.run(
        ["sh", str(HOOK)], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True, text=True
    )


def test_hook_is_present_and_executable() -> None:
    assert HOOK.is_file(), "scripts/git/hooks/pre-push is missing"
    assert HOOK.stat().st_mode & 0o111, "scripts/git/hooks/pre-push is not executable"


def test_hook_refuses_branch_that_tracks_main(tmp_path: Path) -> None:
    _, work = seed_remote(tmp_path)
    git(work, "switch", "-q", "-c", "trapped")
    (work / "file.txt").write_text("change\n", encoding="utf8")
    git(work, "commit", "-q", "-am", "change")
    # Exactly what `git switch -c trapped origin/main` leaves behind.
    git(work, "config", "branch.trapped.remote", "origin")
    git(work, "config", "branch.trapped.merge", "refs/heads/main")

    blocked = run_hook(work)
    assert blocked.returncode != 0, "hook allowed a branch whose upstream is main"
    assert "has main as its upstream" in blocked.stderr

    # End to end in GitHub Desktop's exact form — `git push origin <branch>:main` —
    # with the hook wired the way the installer wires it. A plain `git push` is
    # already refused by git's own `simple` push mode when the names differ, so the
    # explicit refspec is the case that actually reached main before.
    git(work, "config", "core.hooksPath", str(REPO_ROOT / "scripts" / "git" / "hooks"))
    main_before = git(work, "rev-parse", "refs/remotes/origin/main").stdout.strip()
    pushed = git(work, "push", "origin", "HEAD:main", check=False)
    assert pushed.returncode != 0, "push reached main despite the guard"
    assert "refusing to push to main" in (pushed.stdout + pushed.stderr)
    assert git(work, "push", check=False).returncode != 0
    assert git(work, "rev-parse", "refs/remotes/origin/main").stdout.strip() == main_before


def test_hook_refuses_pushing_main_itself(tmp_path: Path) -> None:
    _, work = seed_remote(tmp_path)
    git(work, "switch", "-q", "main")
    blocked = run_hook(work)
    assert blocked.returncode != 0
    assert "the checked-out branch is 'main' itself" in blocked.stderr


def test_hook_honours_piped_refspecs_when_git_provides_them(tmp_path: Path) -> None:
    _, work = seed_remote(tmp_path)
    git(work, "switch", "-q", "-c", "feature")
    piped = subprocess.run(
        ["sh", str(HOOK)],
        cwd=work,
        input="HEAD %s refs/heads/main %s\n" % ("0" * 40, "0" * 40),
        capture_output=True,
        text=True,
    )
    assert piped.returncode != 0
    assert "push refspec targets refs/heads/main" in piped.stderr


def test_hook_allows_a_normal_feature_push(tmp_path: Path) -> None:
    _, work = seed_remote(tmp_path)
    git(work, "switch", "-q", "-c", "feature")
    (work / "file.txt").write_text("change\n", encoding="utf8")
    git(work, "commit", "-q", "-am", "change")
    git(work, "config", "core.hooksPath", str(REPO_ROOT / "scripts" / "git" / "hooks"))

    assert run_hook(work).returncode == 0, "hook blocks a legitimate feature branch"
    assert git(work, "push", "-q", "-u", "origin", "feature", check=False).returncode == 0


def test_installer_closes_the_upstream_trap(tmp_path: Path) -> None:
    _, work = seed_remote(tmp_path)
    target = work / "scripts" / "git"
    target.mkdir(parents=True)
    shutil.copy2(INSTALLER, target / "install-hooks.sh")
    shutil.copytree(REPO_ROOT / "scripts" / "git" / "hooks", work / "scripts" / "git" / "hooks")

    subprocess.run(["sh", str(target / "install-hooks.sh")], cwd=work, check=True,
                   capture_output=True, text=True)

    assert git(work, "config", "--get", "core.hooksPath").stdout.strip() == "scripts/git/hooks"
    assert git(work, "config", "--get", "branch.autoSetupMerge").stdout.strip() == "false"

    # The trap itself: a branch started from origin/main must not inherit it.
    git(work, "fetch", "-q", "origin")
    git(work, "switch", "-q", "--no-track", "-c", "guarded", "origin/main")
    upstream = git(work, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False)
    assert upstream.returncode != 0, "guarded branch still tracks an upstream: %s" % upstream.stdout

    # And with no upstream, a plain `git push` is refused rather than guessed.
    assert git(work, "push", check=False).returncode != 0