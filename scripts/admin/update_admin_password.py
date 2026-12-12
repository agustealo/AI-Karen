#!/usr/bin/env python3
"""Retired legacy administrator utility; intentionally performs no writes."""

if __name__ == "__main__":
    raise SystemExit(
        "Retired unsafe administrator utility. For a fresh installation use "
        "the governed /setup flow or POST /api/auth/first-run/setup. "
        "For existing accounts use the authorized account-management flow. "
        "See docs/FIRST_RUN.md. No account changes were made."
    )
