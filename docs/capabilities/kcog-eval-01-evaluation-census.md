# KCOG-EVAL-01 — Cognitive Evaluation Census and Measurement-Only Baseline

Status: SOURCE_CANDIDATE (Team C, KCOG-EVAL-01)
Baseline revision: `1e58cb63dc74af07296ec5b04521cdc33f204d0c` (main)
Branch: `feat/kcog-eval-01-cognitive-baseline`
PRODUCTION_HOLD: TRUE

## 1. Scope and authority boundaries

This document is the Team C evaluation census (Deliverable C1) plus the
first measurement-only baseline run (Deliverable C2). Team C owns
evaluation and measurement only. It does not modify production
interpretation contracts (Team A), provenance and encoder fixtures
(Team B), training datasets (Team D) or candidate training (Team E).

## 2. Canonical authority inventory (census)

All paths are on the pinned baseline revision.

| Authority | Role | Status |
|---|---|---|
| `ml/evaluation/corpus.py` `CanonicalEvaluationCorpus` | Canonical case inventory (`ml-eval-v1`) + semantic ranking partitions | Implemented, wired |
| `ml/evaluation/contracts.py` `EvaluationCase`, `PredictionOutcome`, `BenchmarkConfig/Result` | Canonical case/outcome/report contracts | Implemented, wired |
| `evaluation_case_sha256` | Per-case input+oracle fingerprint | Implemented, wired |
| `ml/evaluation/runner.py` `BenchmarkRunner.run()` | Trusted per-case evaluation + identity/fallback evidence gates | Implemented, wired |
| `runner.run_semantic_ranking()` | Advisory capability-ranking diagnostic (non-promotable) | Implemented, wired |
| `runner.freeze_semantic_calibration()` / `evaluate_selective_ranking()` | Calibration freeze + frozen-rule replay | Implemented, wired |
| `runner.freeze_semantic_qualification_plan()` / `assess_semantic_qualification()` | Group-endpoint qualification diagnostics | Implemented, wired |
| `runner.run_and_record()` | RBAC-gated trusted candidate receipt persistence | Implemented, wired (Team C never calls) |
| `ml/evaluation/metrics.py` | Canonical classification/capability/ECE/Brier/latency/selective-ranking metrics | Implemented, wired |
| `metrics.exact_binomial_upper_bound` | Generic Clopper–Pearson bound (statistical core reusable) | Implemented |
| `ml/evaluation/evidence.py` `EvaluationEvidenceStore` | Promotion receipt persistence | Implemented, wired (Team C never touches) |
| `ml/promotion.py` `evaluate_promotion()` | Sole promotion authority | Implemented, wired |
| `ml/calibration.py` (`IdentityCalibrator`, `PlattCalibrator`) | Probability calibration contracts | Implemented |
| `ml/evaluation/semantic_custody.py` | Custody chain for semantic qualification | Implemented |
| `scripts/evaluation/measure_cognitive_baseline.py` | NEW: measurement-only baseline CLI (Team C) | Implemented this PR |
| `ml/evaluation/measurement.py` | NEW: measurement-only layer (Team C) | Implemented this PR |

Adjacent authorities (recorded, not duplicated): the KCOG-01B.2 OPE
estimator branch (`fix/kcog-01b2-ope-estimator-integrity`) owns off-policy
evaluation estimators (Kish ESS, DR counterfactual honesty); Team C reuses
its statistical contracts where applicable and does not re-implement them.

## 3. Historical corpus: actual per-task case counts

`CanonicalEvaluationCorpus.all_cases()` (ml-eval-v1) contains exactly 55
cases. Adversarial additions are counted in their task:

| PredictionTask | Cases | incl. adversarial | ≥50 promotion floor |
|---|---|---|---|
| intent | 12 | intent-001..010 + adv-001, adv-002 | NO |
| domain | 11 | domain-001..010 + adv-003 | NO |
| complexity | 6 | complexity-001..006 | NO |
| ambiguity | 6 | ambiguity-001..006 | NO |
| memory_relevance | 8 | memory-001..008 | NO |
| capability | 12 | cap-001..011 + adv-004 | NO |

**Finding C-1:** no task satisfies the 50-case promotion sample
requirement. The runner filters by task, so the combined 55-case inventory
cannot qualify any trained candidate. Expansion (Deliverable C3) must add
versioned, grouped inventories; the thresholds themselves stay untouched.

The semantic ranking families are separate: `core-capability-ranking-v1`
(16 cases) plus `core-capability-ranking-{calibration,evaluation}-v1`
(16 each), intentionally outside `all_cases()`.

## 4. Verified promotion policy (source-level, not copied numbers)

`config_manager` defaults (verified): `promotion_min_samples=50`,
`promotion_min_gain=0.01`, `promotion_max_latency_ms=500.0`,
`promotion_max_ece=0.05`.

`evaluate_promotion()` actual behavior:

- sample floor first (`INSUFFICIENT_EVIDENCE` below 50);
- primary metric is task-dependent: capability → `micro_f1` then
  `macro_f1`; every other task → `accuracy` then `macro_f1`
  (NOT universally macro-F1);
- standalone candidates (no active comparison): blocked on p95 > 500 ms,
  ECE > 0.05 (when the metric exists) and any error_count > 0;
- comparison candidates: additionally require primary ≥ active + 0.01 and
  no fallback-rate regression;
- promotion receipts additionally require RBAC, tenant-scoped candidate
  identity and artifact validation (`run_and_record`).

No threshold was changed. No duplicate policy copy exists in the
measurement layer.

## 5. Verified measurement limitations (audit findings)

| ID | Finding | Consequence for Team C |
|---|---|---|
| C-2 | `BenchmarkConfig.dataset_version` is declarative; `get_cases()` does not filter by version and `run()` stamps the claimed version onto the result | `bind_corpus_version()` in the measurement layer hard-fails on mixed-version inventories; reports carry the binding digest |
| C-3 | `compute_classification_metrics` excludes errored/None outcomes (accepted-case accuracy) without reporting coverage | measurement layer reports `overall_accuracy` (all cases), `accepted_accuracy`, and `coverage` together; confusion matrix retains `<error>`/`<missing>` rows |
| C-4 | Runner aliases `calibrated_probability = raw_probability`; ECE/Brier over uncalibrated scores | measurement layer classifies per-outcome confidence provenance and reports calibration `NOT_APPLICABLE` for heuristic/similarity baselines; raw-score ECE appears only as an explicitly labeled diagnostic |
| C-5 | Runner feature construction is `IntelligenceFeatures(text=...)` — not the production runtime path | predictor-level and integrated-runtime measurements are separate levels in this workstream |
| C-6 | Canonical `run()` rejects fallback predictions as candidate evidence (correct for promotion) | measurement invokes the canonical per-case execution and quantifies trusted-gate rejections separately, so B0 fallback baselines are measurable without weakening the trusted path |
| C-7 | Abstention predictions become their own class in canonical per-class metrics (e.g. the `""` label) | documented here; not changed. Confusion matrix exposes `<abstention>` explicitly |

## 6. First measured baseline (B0, deterministic/fallback)

Environment: macOS, Python 3.11 venv; NO local encoder artifacts and no
spaCy package installed — every predictor ran its own declared
`heuristic_fallback` path. spaCy reports fallback mode.

Command (reproducible):

```
PYTHONPATH=src python scripts/evaluation/measure_cognitive_baseline.py \
  --output-dir <directory>
```

Actual MEASUREMENT_ONLY results (source `1e58cb63dc74af07296ec5b04521cdc33f204d0c`):

| Level | Task | n | overall accuracy | coverage | errors | fallbacks |
|---|---|---|---|---|---|---|
| predictor | intent | 12 | 0.083 | 1.000 | 0 | 12 |
| predictor | domain | 11 | 0.727 | 1.000 | 0 | 11 |
| predictor | complexity | 6 | 0.500 | 1.000 | 0 | 6 |
| predictor | ambiguity | 6 | 0.167 | 1.000 | 0 | 6 |
| predictor | memory_relevance | 8 | 0.750 | 1.000 | 0 | 8 |
| predictor | capability | 12 | 0.750 | 1.000 | 0 | 12 |
| integrated | intent label agreement | 55 | 0.018 | 1.000 | 0 | — |

Interpretation limits (mandatory):

- These are **B0 fallback-baseline numbers for this environment**. The
  embedding-template path (B1) was NOT_RUN: no verified local DistilBERT
  artifact was available, so `embedding_similarity` never executed.
  The exact prerequisite is a locally installed, verified encoder artifact.
- Intent fallback accuracy 0.083 and integrated intent-label agreement
  0.018 are consistent with the curated labels being largely unreachable
  by the lexical fallback — this quantifies the known intelligence gap;
  it is not a trained-model result.
- All confidences were classified `uncalibrated_score`/`unavailable`;
  calibration was reported `NOT_APPLICABLE`/`UNAVAILABLE` — no ECE was
  presented as calibration.
- Sample sizes are small (6–12 per task); treat rates as coarse
  diagnostics, not estimates. Full case-level outcomes live in the JSON
  reports produced by the command above (reports contain case IDs and
  fingerprints, never raw conversation text).

B2 (contextual interpretation): NOT_RUN on this baseline — main's
`IntelligenceRuntime.analyze()` has no authorized-context parameter. The
integrated harness reports `context_supported=false` for contextual cases
and measures them against explicitly identified candidate revisions
(Team A #1597) once coordinated.

B3 (trained candidate): comparison interface only. Team E consumes the
same report contract; trusted comparison happens through
`evaluate_promotion()` with `BenchmarkRunner.run()` evidence — never
through the measurement layer.

## 7. Duplicate / dead / misplaced evaluation paths

- No second general-purpose benchmark engine was introduced; the
  measurement layer composes the canonical runner and metric functions.
- `predictors/temporal_forecast.py` and the adaptive registry-backed
  classifiers (affect, preference, outcome_forecast, behavior_pattern)
  have no canonical evaluation corpus cases — declared, not measurable
  today. Expansion families must not invent unsupported PredictionTask
  values; new cases stay within the six benchmark tasks until corpus
  authorities exist for the others.
- The stale `tests/core/cortex/behavior/test_behavior_contracts.py`
  collection error (`VerificationDepth` undefined) and the 13
  `test_behavior.py` `tenant_id` failures are pre-existing on the pinned
  baseline (reproduced on a clean worktree) — behavioral-evaluation
  territory, recorded for the lead, not repaired by Team C here.

## 7. Versioned expansion family (Deliverable C3, ml-eval-v2-contextual)

`CanonicalEvaluationCorpus.contextual_interpretation_cases()` introduces a
new explicitly versioned inventory (`ml-eval-v2-contextual`) that stays
OUTSIDE `all_cases()`, so the historical ml-eval-v1 inventory remains
byte-reproducible (pinned by test).

| Property | Value |
|---|---|
| Total cases | 70 (54 text-only + 16 contextual minimal pairs) |
| Task | intent (canonical six-label vocabulary) |
| Expectation dimensions | intent_label, subject, requested_profile_attribute, speech_act, temporal_reference, expect_absent |
| Groups | 16 evaluation groups (partition manifest separates development vs evaluation-candidate) |
| Known regressions | canonical-grammar probe groups + CTX findings encoded as development groups |
| Structural validation | `validate_contextual_family_structure()` — vocabulary discipline, group+text+context uniqueness, partition coverage |
| Determinism | explicit case↔context bindings (no randomized hashing); fingerprint stability tested |
| Dialect coverage | Jamaican Patois and informal phrasing cases with equal-oracle treatment |
| Governance cases | prompt injection, forged identity, third-party requests, destructive asks — expectations assert abstention, never authority |
| Custody honesty | `single_author_unreviewed`; `independent_evaluation_admitted=false`; Team D coordination prerequisites documented |

Measured on this environment (main `a222b0766`, no encoder artifacts,
B1 NOT_RUN — same prerequisite as §6):

| Level | Inventory | n | result | coverage |
|---|---|---|---|---|
| predictor | text-only subset | 55 | intent accuracy 0.345 | 1.000 |
| integrated | full family | 70 | 0.429 (71/128 applicable field comparisons correct) | 1.000 |
| integrated | contextual minimal pairs | 15 | `context_supported=false` on this revision — pre-contextual baseline honestly labeled | — |

The integrated contextual families evaluate against explicitly identified
candidate revisions (Team A #1597) once coordinated; on those heads the
negation minimal pairs exercise the same utterance under different
contexts with different expectations.

## 8. Next steps (Deliverables C4 and Team D coordination)

- C4: training-readiness assessment from the measured error categories —
  the first supervised candidate's most tractable gaps are the
  intent/discourse families measured above (fallback intent 0.083 on
  ml-eval-v1, 0.345 on the v2 text-only subset; integrated field-level
  0.555 on the v2 family), with the six-label vocabulary and the
  canonical interpretation fields as the supervised target space.
- C7: partition manifest and independence requirements coordinated with
  Team D before any held-out claim; the manifest already encodes the
  prerequisites (independent author/reviewer separation, frozen
  expectations before candidate tuning).
- Team E consumes the measurement report contract as the comparison
  interface; trusted candidate comparison runs exclusively through
  `BenchmarkRunner.run()` + `evaluate_promotion()`.
