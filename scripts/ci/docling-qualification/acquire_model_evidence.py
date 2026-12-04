"""Acquisition-only proof for public trusted model candidates; never load weights.

Resolve the reviewed source ref once, download only named files from the
resulting full commit, check upstream weight digests and capture metadata.
A receipt is not production approval, a dependency lock, or legal clearance.
"""
from __future__ import annotations

import hashlib
import json
import re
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
    manifest = json.loads((ROOT / "advanced-model-candidates.json").read_text())
    require(manifest["schema_version"] == 1 and manifest["scope"] == "qualification_only",
            "unexpected candidate manifest")
    require(len(manifest["models"]) == 2, "unexpected model count")
    api = HfApi(endpoint="https://huggingface.co", token=False)
    receipts = []
    total = 0
    with tempfile.TemporaryDirectory() as directory:
        for model in manifest["models"]:
            repo = model["repo_id"]
            require(repo in {"docling-project/docling-layout-heron", "docling-project/docling-models"},
                    "repository not approved for qualification")
            info = api.model_info(repo, revision=model["source_ref"], files_metadata=True, token=False)
            revision = info.sha or ""
            require(SHA.fullmatch(revision) is not None, "immutable revision missing")
            if SHA.fullmatch(model["source_ref"]):
                require(revision == model["source_ref"], "pinned revision changed")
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
                if name == model["weight"]:
                    require(digest == model["weight_sha256"], "downloaded weight digest mismatch")
                if relative.suffix == ".json":
                    parsed = json.loads(path.read_text(encoding="utf-8"))
                    require(isinstance(parsed, dict) and not parsed.get("auto_map"),
                            "custom remote model code is not permitted")
                files.append({"path": name, "bytes": item.size, "sha256": digest})
            receipts.append({"role": model["role"], "repo_id": repo,
                             "requested_ref": model["source_ref"], "resolved_revision": revision,
                             "declared_card_license": model["expected_license"], "files": files})
    print(json.dumps({"scope": "public_model_acquisition_only", "status": "passed",
                      "total_bytes": total, "models": receipts}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
