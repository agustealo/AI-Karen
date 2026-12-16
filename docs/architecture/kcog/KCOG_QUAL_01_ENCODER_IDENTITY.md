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
