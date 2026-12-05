"""Acquisition-only proof for public trusted model candidates; never load weights.

Resolve the reviewed source ref once, download only named files from the
resulting full commit, check upstream weight digests and capture metadata.
A receipt is not production approval, a dependency lock, or legal clearance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path

from huggingface_hub import HfApi, hf_hub_download

ROOT = Path(__file__).resolve().parent
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_METADATA_BYTES = 1024 * 1024
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--materialize", type=Path, help="new qualification-only asset directory")
    parser.add_argument("--layout", choices=("heron", "heron-101"), default="heron")
    args = parser.parse_args()
    output = args.materialize
    if output is not None:
        require(not output.exists(), "refusing to overwrite asset directory")
        require(args.layout == "heron", "alternative materialization not qualified")
    manifest = json.loads((ROOT / "advanced-model-candidates.json").read_text())
    require(manifest["schema_version"] == 1 and manifest["scope"] == "qualification_only",
            "unexpected candidate manifest")
    require(len(manifest["models"]) == 2, "unexpected model count")
    baseline = {model["role"]: model for model in manifest["models"]}
    require(set(baseline) == {"layout", "table_structure"}, "unexpected model roles")
    layout_repo = {"heron": "docling-project/docling-layout-heron",
                   "heron-101": "docling-project/docling-layout-heron-101"}[args.layout]
    layout = baseline["layout"] if args.layout == "heron" else manifest["layout_alternatives"][args.layout]
    require(layout["role"] == "layout" and layout["repo_id"] == layout_repo,
            "layout profile mismatch")
    require(baseline["table_structure"]["repo_id"] == "docling-project/docling-models",
            "table profile mismatch")
    models = [layout, baseline["table_structure"]]

    api = HfApi(endpoint="https://huggingface.co", token=False)
    receipts = []
    total = 0
    with tempfile.TemporaryDirectory() as directory:
        staging = Path(directory) / 'verified'
        staging.mkdir()
        for model in models:
            repo = model["repo_id"]
            require(repo in {layout_repo, "docling-project/docling-models"},
                    "repository not approved for qualification")
            info = api.model_info(repo, revision=model["source_ref"], files_metadata=True, token=False)
            revision = info.sha or ""
            require(SHA.fullmatch(revision) is not None, "immutable revision missing")
            require(SHA.fullmatch(model['source_ref']) is not None and revision == model['source_ref'],
                    'immutable reviewed revision required')
            require(set(model['file_sha256']) == set(model['files']), 'incomplete file digest lock')
            card = info.card_data
            require(card is not None and card.get("license") == model["expected_license"],
                    f"{repo}: model card license changed or missing")
            siblings = {item.rfilename: item for item in (info.siblings or [])}
            require(DIGEST.fullmatch(model["weight_sha256"]) is not None, "invalid expected digest")
            require(model["weight"] in model["files"], "missing approved weight")
            require(len(set(model["files"])) == len(model["files"]), "duplicate requested files")
            files = []
            for name in model["files"]:
                relative = Path(name)
                require(not relative.is_absolute() and ".." not in relative.parts,
                        "unsafe candidate path")
                require(relative.suffix in {".md", ".json", ".safetensors"},
                        "executable or unsupported artifact rejected")
                item = siblings.get(name)
                require(item is not None and item.size is not None and item.size > 0,
                        f"{repo}/{name}: missing size metadata")
                if name == model["weight"]:
                    require(item.lfs is not None and item.lfs.sha256 == model["weight_sha256"],
                            "published weight digest mismatch")
                else:
                    require(item.size <= MAX_METADATA_BYTES, "metadata file too large")
                total += item.size
                require(total <= MAX_TOTAL_BYTES, "aggregate acquisition budget exceeded")
                path = Path(hf_hub_download(repo_id=repo, filename=name, revision=revision,
                                            cache_dir=directory, token=False,
                                            endpoint="https://huggingface.co"))
                require(path.stat().st_size == item.size, "downloaded size mismatch")
                digest = digest_file(path)
                require(DIGEST.fullmatch(model['file_sha256'][name]) is not None and
                        digest == model['file_sha256'][name], 'downloaded file digest mismatch')
                if name == model["weight"]:
                    require(digest == model["weight_sha256"], "downloaded weight digest mismatch")
                if relative.suffix == ".json":
                    parsed = json.loads(path.read_text(encoding="utf-8"))
                    require(isinstance(parsed, dict) and not parsed.get("auto_map"),
                            "custom remote model code is not permitted")
                if output is not None:
                    target = staging / repo.replace('/', '--') / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, target)
                files.append({"path": name, "bytes": item.size, "sha256": digest})
            receipts.append({"role": model["role"], "repo_id": repo,
                             "requested_ref": model["source_ref"], "resolved_revision": revision,
                             "declared_card_license": model["expected_license"], "files": files})
        if output is not None:
            # Publish only after every requested asset has passed all checks.
            shutil.copytree(staging, output)
    print(json.dumps({"scope": "public_model_acquisition_only", "status": "passed",
                      "layout_profile": args.layout, "total_bytes": total, "models": receipts}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
