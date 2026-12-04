"""Verify removed MuPDF dependency is absent from the actual built API image.

This is a named package/module/file audit, not a complete SBOM or legal opinion.
Executed inside the production image via stdin; no application initialization.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from importlib.metadata import distributions
from importlib.util import find_spec


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def main() -> None:
    forbidden = {"pymupdf", "pymupdfb", "fitz", "mupdf"}
    names = {normalize(d.metadata["Name"]) for d in distributions()}
    packages = sorted(names & forbidden)
    modules = [name for name in ("fitz", "pymupdf") if find_spec(name) is not None]
    os_names = subprocess.check_output(
        ["dpkg-query", "-W", "-f=${binary:Package} ${db:Status-Status}\\n"], text=True
    ).splitlines()
    os_packages = sorted(line for line in os_names
                         if line.endswith(" installed") and "mupdf" in line.split()[0].lower())
    native_files = []
    for root in ("/usr", "/opt", "/app", "/lib", "/lib64"):
        if not os.path.isdir(root) or os.path.islink(root):
            continue
        def fail_scan(error: OSError) -> None:
            raise error
        for directory, dirs, filenames in os.walk(root, onerror=fail_scan):
            # Search installed files; do not traverse user/model data or source audit fixtures.
            for name in filenames:
                if "mupdf" in name.lower() and (
                    ".so" in name.lower() or name.lower().endswith((".a", ".dll", ".dylib"))
                    or name.lower() in {"mupdf", "mutool"}
                ):
                    native_files.append(os.path.join(directory, name))
    result = {"scope": "actual_api_image_named_mupdf_absence", "python_packages": packages,
              "python_modules": modules, "os_packages": os_packages,
              "native_files": sorted(native_files), "python_distribution_count": len(names)}
    print(json.dumps(result, sort_keys=True))
    if packages or modules or os_packages or native_files:
        raise RuntimeError("MuPDF remains present in actual API image")


if __name__ == "__main__":
    main()
