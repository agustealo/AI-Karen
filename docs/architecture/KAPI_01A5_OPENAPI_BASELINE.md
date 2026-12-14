# KAPI-01A.5 — Private canonical OpenAPI baseline capture

Status: candidate capture/verification implementation, not released baseline.
Reconciled base: `2a261c4c704fa13a07da2230ae6aef7eff69f554` after #1560 merged; both previous CI gates retained. PRODUCTION_HOLD remains true.

## Evidence contract

Reuse the canonical factory and existing mounted census. No public endpoint,
new registry, SDK, release approval, deployment or new dependency. Capture
the exact generated OpenAPI and mounted inventory together in one versioned
JSON envelope. SHA-256 of deterministic canonical JSON identifies the
document and complete evidence payload; this is not a signature, byte hash
of an arbitrary export, or compatibility verdict. Census format 1 and the
candidate format 2 from #1561 are supported without requiring that unmerged
PR. Where a census document digest exists it must match.

The revision and profile are explicitly operator-declared, not verified
build provenance. Record installed generator versions; no env dump,
credentials or full config. Private capture may include sensitive internal
schema examples, paths or descriptions: never publish, commit, upload or
paste it. Write exclusively to an owner-only POSIX directory and mode 0600
file. No overwrite or auto-promotion. An integrity check validates internal
consistency, not trusted origin: a party who can edit both content and
digest can replace the candidate. No lifespan, authorization, actual
consumer journey or deployment proof. The CLI refuses deferred routing.

## Reproduction (normally configured disposable local runtime)

```sh
mkdir -m 700 "$HOME/karen-contract-evidence"
REVISION=$(git rev-parse HEAD)
PYTHONPATH=src python -m ai_karen_engine.server.openapi_baseline capture \
  --revision "$REVISION" --profile local-full \
  --output "$HOME/karen-contract-evidence/observed-$REVISION.json"
PYTHONPATH=src python -m ai_karen_engine.server.openapi_baseline verify \
  "$HOME/karen-contract-evidence/observed-$REVISION.json"
```

Capture writes even when the census finds conflicts, returning 1 so the
observation is retained without a false clean result. Verify checks internal
integrity (exit 0 does not mean conflict-free). Compare two files of the
same declared profile with `compare BEFORE AFTER`: exit 1 on document,
mounted inventory or generator-version change, or either conflicting census;
2 on invalid input or mismatched profiles. Historical census format 1 lacks
reference-integrity evidence; verification never adds such evidence to it. No automatic semantic diff,
breaking-change classification or public V1 acceptance.

The local operator must record verified image/source provenance, actual
configuration profile, generator versions, mounted route integrity,
runtime authorization, consumer compatibility and independent approval
before a deliberately selected public surface is eligible for release.
A clean candidate is not a public contract. An immutable released
baseline needs versioned, review-controlled artifact storage and a
compatibility policy; no release artifact is created in this slice.

## Tests

`PYTHONPATH=src pytest tests/architecture/test_openapi_baseline.py -q`

Existing Main Quality Gate runs these tests alongside mounted census
fixtures. Synthetic real FastAPI apps exercise deterministic capture,
detachment, invalid revision/profile, conflicts, mutation detection,
duplicate JSON keys, exclusive files and symlink refusal, private
permissions, changing generator rejection, historical census compatibility, missing v2
integrity fields and exact document/hidden-route compare semantics.
Full configured capture remains local-team evidence. No live baseline
captured by this PR. Exact-head CI and independent review pending.
