"""Discover a proposed lock for one reviewed candidate; never authorize inference."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from huggingface_hub import HfApi, hf_hub_download
from acquire_model_evidence import SHA, DIGEST, MAX_TOTAL_BYTES, MAX_METADATA_BYTES, digest_file, require

REPO = "docling-project/docling-layout-heron-101"
FILES = ("README.md", "config.json", "preprocessor_config.json", "model.safetensors")
WEIGHT = "model.safetensors"


def main() -> None:
    api = HfApi(endpoint="https://huggingface.co", token=False)
    info = api.model_info(REPO, revision="main", files_metadata=True, token=False)
    revision = info.sha or ""
    require(SHA.fullmatch(revision) is not None, "immutable revision missing")
    pinned = api.model_info(REPO, revision=revision, files_metadata=True, token=False)
    require(pinned.sha == revision, "revision mismatch")
    require(pinned.card_data is not None and pinned.card_data.get("license") == "apache-2.0",
            "unexpected candidate license")
    siblings = {item.rfilename: item for item in pinned.siblings or []}
    total = 0
    metadata = {}
    hashes = {}
    for name in FILES:
        item = siblings.get(name)
        require(item is not None and item.size is not None and item.size > 0,
                "missing file size: " + name)
        total += item.size
        require(total <= MAX_TOTAL_BYTES, "candidate exceeds acquisition budget")
        if name == WEIGHT:
            require(item.lfs is not None and DIGEST.fullmatch(item.lfs.sha256 or "") is not None,
                    "missing published weight digest")
            hashes[name] = item.lfs.sha256
        else:
            require(item.size <= MAX_METADATA_BYTES, "metadata too large")
    with tempfile.TemporaryDirectory() as directory:
        for name in FILES:
            if name == WEIGHT:
                continue
            path = Path(hf_hub_download(repo_id=REPO, filename=name, revision=revision,
                                        cache_dir=directory, token=False,
                                        endpoint="https://huggingface.co"))
            require(path.stat().st_size == siblings[name].size, "downloaded size mismatch")
            hashes[name] = digest_file(path)
            if name.endswith(".json"):
                parsed = json.loads(path.read_text(encoding="utf-8"))
                require(isinstance(parsed, dict) and not parsed.get("auto_map"),
                        "custom remote model code rejected")
                metadata[name] = parsed
    print(json.dumps({"scope": "candidate_lock_proposal_only",
                      "status": "review_required",
                      "weight_downloaded": False,
                      "inference_authorized": False,
                      "candidate_bytes": total,
                      "candidate": {"role": "layout", "repo_id": REPO,
                                    "source_ref": revision, "expected_license": "apache-2.0",
                                    "files": list(FILES), "weight": WEIGHT,
                                    "weight_sha256": hashes[WEIGHT], "file_sha256": hashes},
                      "config_metadata": metadata}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
