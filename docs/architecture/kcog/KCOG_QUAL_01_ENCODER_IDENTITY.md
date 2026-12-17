# KCOG-QUAL-01 encoder identity handoff

Status: implementation candidate; controlled regressions and exact-head real model
qualification are separate gates. PRODUCTION_HOLD remains TRUE.

## Authority and lifecycle

ModelDownloadControlService validates repository, reviewed revision, channel and
license before queueing. ModelDownloadWorker and ModelDownloadRepository own the
lease and completed job. ModelOrchestratorService writes the content baseline
only after a fresh exact-SHA transfer (HF Hub or direct HTTPS), using the existing
installation ledger, not the intelligence training registry. Publication recovery
preserves that entry, its artifact digest and the existing publication identity;
the same digest is carried in completed-job result JSON. A pending publication
marker is not a finalized installation.

The encoder reads the configured installation ledger and selects its current
digest-bearing installation before considering unmanaged directory discovery.
An invalid selected installation fails closed rather than silently selecting an
older snapshot or alias. It matches the exact repository and installed path,
checks revision and digest schema, and observes the regular files before loading. SHA-shaped directories, legacy entries, arbitrary model
aliases and HF cache directory names are not evidence. Short names resolve via
the canonical recommendation catalog only when unambiguous. No new model store
or migration owner is introduced. The local ledger and transfer process are
trusted installation-administrator inputs, not publisher signatures. Direct
HTTPS checks upstream sizes and available LFS digests; HF Hub is the existing
pinned SDK transport. A matching local digest does not independently authenticate
the publisher, establish immutable storage or authorize inference.

The runtime checks file and directory identity (inode, device, size, mode,
mtime, ctime, link count) and configuration at load and observation boundaries;
drift invalidates the cache and degrades the encoder until reload. The loaded
checkpoint also binds the canonical ledger file fingerprint and exact selected
receipt (including publication identity). A changed ledger is reparsed through
ModelOrchestratorService; unrelated entries do not invalidate the encoder, but
detach, changed selected receipt, missing ledger or invalid metadata does.
Revalidation also resolves the current configured authority; switching registry
or model root invalidates the loaded receipt even if the old ledger still exists.
This is checked before and after uncached inference, and before cached returns.
Ordinary inference does not read the weights for hashing. This is not protection from a
privileged concurrent writer who controls the ledger, model files and process.
Unmanaged HF-cache symlink trees remain unresolved rather than following links
for trusted digest evidence. Existing artifact replacement/reference admission
is a separate Model Runtime responsibility; no reference reservation is activated.

## Teams C/D/E shared identity fields

Use the existing SemanticEncoding model_id and model_version and metadata:

| Field | Meaning |
| --- | --- |
| model_id | Configured loaded encoder identity; repository_id identifies the verified source |
| model_version | Evidence-backed exact upstream revision, otherwise empty |
| checkpoint_provenance | governed_installation, pinned_transport_observed, unverified, or unavailable |
| repository_id / declared_upstream_revision / download_method | Matching installation record, not path-derived guesses |
| artifact_sha256 | Observed content digest; only trust as installation-matching when artifact_digest_verified is true |
| artifact_digest_verified | Local content matches the recorded installation digest |
| config_sha256 | Existing diagnostic hash of the effective encoder configuration |
| embedding_dimension / SemanticEncoding.dimensions | Actual loaded model dimension and observed output length |
| pooling_strategy / normalization | Effective pooling configuration and L2 output contract |
| feature_version | IntelligenceFeatures/Prediction feature-schema version; not inferred from the encoder revision |

Feature consumers must bind all required identity and schema fields to their own
training/evaluation/serving contract; matching a model name or revision alone
cannot establish feature parity. Missing or unverified identity is not
qualification evidence. Do not infer publisher authenticity or immutable revision.
The standalone real-model diagnostic uses the actual pinned transport and ledger
writer in a disposable runner, not a fake production download job. It must remain
non-authorizing and non-promoting, and retain existing thresholds.

The existing encoder cache has a read path but no active writer; this change
rejects legacy unbound observations and does not activate a cross-tenant cache.

## KCOG-INTEG-02 — consumer contract v1 (2026-12-17)

Contract identifier: `kcog-encoder-feature-identity-v1`. This is a **contract
handoff and diagnostic identity baseline**, not a qualified numerical feature
schema, independent holdout, or activation record.

The actual exact-head Training Engine Proof ranking evaluation receipts at
`b8b1b810e3e1963d49054f713f212f36e0cbb77c` bind the following:

| Receipt field | DistilBERT | MiniLM |
| --- | --- | --- |
| model_id | distilbert-base-uncased | sentence-transformers/all-MiniLM-L6-v2 |
| model_version | 12040accade4e8a0f71eabdb258fecc2e7e948be | c9745ed1d9f207416be6d2e6f8de32d1f16199bf |
| artifact_sha256 | 85a629bb563460819a19652b7a3d489218b2dc6f6ce64a612fec1b044ca75dab | fdd4fe8a3b820a87c647846109e66fe865f8b74b9e7017f660cccd19ff4dc6bc |
| config_sha256 | e2778b34b32cabbf9079091021faadc9ee851e61e8e20dcccee5aa28c43c6246 | 49bb63941160664c30dd0ae6cfbcced2a72dff40be884407b55f83f136721cd9 |
| pooling_strategy | mean | masked_mean |
| max_length | 512 | 256 |
| normalization | L2 (encoder source contract) | L2 (encoder source contract) |
| observed dimension | not present in ranking summary; capture from actual loaded metadata/output | not present in ranking summary; capture from actual loaded metadata/output |

Sources: [DistilBERT job](https://github.com/agustealo/AI-Karen/actions/runs/49843037288/job/153581491531)
and [MiniLM job](https://github.com/agustealo/AI-Karen/actions/runs/49843037288/job/153581492048).
Both observed matching artifact at start/end, matching configuration and ready
encoder at completion; both expressly report runtime_authorized=false,
promotion_eligible=false and revision_immutable=false. Those exact config
hashes can be compared only against the same effective config, including
environment-specific fields; they are not universal per-model constants.
The ranking diagnostic is not B1 cognitive classification. Do not use a
nominal model dimension as evidence of a loaded vector.

### Consumer identity envelope and decision boundary

Bind together the contract identifier, source revision, repository_id,
model_id, exact model_version, artifact_sha256 with verified flag, checkpoint
provenance, effective config_sha256, observed dimension, pooling_strategy,
max_length, L2 normalization, and canonical signed/verified feature schema
identity. Obtain these from the actual canonical owner at load/observation,
not from filenames or a copied handoff. Tokenizer and checkpoint files are
bound by the installation digest; record the effective tokenizer settings
including truncation and padding from the loaded config/source. Record
ordered feature names, feature_version, numeric dtype, transform identifier
and transform artifact digest if applicable, context applicability and
missingness rules, and exact dataset/partition receipt identifiers. Feature
schema and transformation remain **UNRESOLVED** until Team E supplies and
tests them. No trust if any required identity is missing, changed, unverified,
dimension mismatched, or fallback-used; compare qualification identity at
training, evaluation and serving boundaries. Do not convert a diagnostic
identity into a runtime admission grant. Preserve existing registry and
installation owners.

### E1 implementation constraints verified in source

- `training/dataset_import.py` and `training/consumption_evidence.py` both
  cap numerical maps at 128 and impose finite values, with snapshot byte
  bounds. No truncation/padding or one-sided limit increase.
- `training/sklearn_executor.py` checks ordered schema and versions before
  converting to matrices but uses row-level train_test_split. Group family
  identities must be backed by reviewed, versioned dataset manifest and
  verified at selected fit/holdout indices. Reject impossible independent
  partition; no silent fallback to row split.
- `predictors/registry_classifier.py` resolves token_count, sentence_count,
  entity_count, semantic_embedding_N indices and nested namespace paths
  against IntelligenceFeatures. The current name resolver alone does not
  prove encoder identity or exact input-vector length. Verify schema,
  transform, observed encoder identity and dimensions before registry
  prediction, including omitted/reordered/extra features and context drift.
  Reuse the current owner, not a parallel inference path.
- A bounded non-embedding scalar baseline may be tested using synthetic
  fixtures, but may not be presented as trained encoder-based cognition.
  Full encoder dimensions and representation require a reasoned joint
  choice of bounded derived representation or reviewed admission/schema
  revision. No arbitrary prefix of a vector is an approved transform.

C consumes the same applicable case IDs, oracle inventory and exact
observed configuration for B1, with context, coverage, errors and cold/warm
latency separately reported. D owns independently reviewed groups and rights;
no known regression enters independent holdout. E owns executable schema parity,
group-partition proof and registry compatibility. Trusted training and
activation remain blocked.

### Unfinished gates

Current main `2d56dbf32d99067cd7432e9f2890edd6bdc035e8` overlaps the
download-control service through #1601 license acceptance persistence.
Retain that tenant-scoped consent lifecycle and installation digest admission
when reconciling. No claims of publisher authentication, immutable storage,
or current-main integration qualification. Ollama live qualification,
review-thread confirmation, observed dimensions, concrete versioned feature
mapping, group-disjoint dataset, B1 measurement and independent review remain
outstanding.
