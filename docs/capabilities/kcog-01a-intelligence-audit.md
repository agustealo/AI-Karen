# KCOG-01A — Intelligence Inventory and Baseline

**Status:** audit complete (Phase A of KCOG-01, Cognitive Intelligence Initiative)
**Repository revision:** `main` @ `9bd0daee29721e42f405621e2cebb26cfc540a37`
**Runtime revision:** local `ai-karen-api` container, Python 3.11.18, audited 2026-12-16 (read-only probes; no source modified)
**Method:** direct source read of every audited module on the exact revision, plus read-only runtime probes inside the live container (imports, artifact census, canonical-accessor construction, predictor invocations). No benchmark was fabricated and no trained model is claimed.

**Status vocabulary** (aligned with `docs/capabilities/baseline.v1.json` conservatism):
`declared` (types/constants only) → `implemented` (real logic) → `wired` (a production caller invokes it) → `available` (dependencies + artifacts present in this deployment) → `trained` (a Karen-owned artifact was fitted from data) → `calibrated` (fitted calibrator active for the task) → `proven` (canonical benchmark receipt recorded in `EvaluationEvidenceStore`).

---

## 1. Executive finding

Karen's intelligence layer is **architecturally complete and honestly provenance-labeled, but entirely untrained and context-blind in its live wiring.**

- The `MLModelRegistry` is **empty** in this deployment: 0 manifests, 0 Karen-owned trained artifacts anywhere on disk, 0 benchmark receipts. Every registered predictor runs on deterministic heuristics or raw embedding similarity. Nothing is `trained`, `calibrated`, or `proven`.
- The canonical chat path feeds `IntelligenceRuntime.analyze()` the current text plus identifiers — **never the conversation turns** — so every contextual utterance is classified in isolation. Live probe: "What about mine?", "Not anymore", and "Do it" all return `information_seeking` at confidence **0.0** (uncalibrated cosine similarity to canned English templates).
- The fix shape for context is **wiring, not new architecture**: the interpretation contract already declares `subject`, `temporal_reference`, `evidence_needs` and companions; deterministic resolvers (`referenced_profile_attribute`, `resolve_temporal_text`) already exist and already receive messages at other call sites. They are simply not connected to the interpretation.

---

## 2. Cognitive capability inventory

Registration evidence: `IntelligenceRuntime._register_predictors()` (`intelligence_runtime.py:63-118`), confirmed live via `get_intelligence_runtime()` — 11 predictors registered.

| Capability (task) | Implementation | Declared | Implemented | Wired | Available | Trained | Calibrated | Proven | Live evidence |
|---|---|---|---|---|---|---|---|---|---|
| Linguistic analysis (spaCy) | `linguistic/spacy_analyzer.py` | ✅ | ✅ | ✅ | ✅ en_core_web_sm 3.8.0 | pretrained (shared infra) | n/a (NER conf forced 0.0, honest) | ❌ | ready, no fallback; 15 MB artifact |
| Semantic encoder | `ml/encoders/distilbert.py` | ✅ | ✅ | ✅ | ✅ distilbert-base-uncased (257 MB HF cache, offline) | pretrained (shared infra) | n/a | ❌ | real 768-dim embedding, `fallback_mode=False`; `model_version='current'` placeholder provenance |
| Intent | `ml/predictors/intent.py` | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ (conf forced 0.0 — honest) | ❌ | cosine vs 6 canned templates, min 0.35; heuristic keyword fallback (6 curated burn cases pass) |
| Domain | `ml/predictors/domain.py` | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | heuristic → `unknown` |
| Complexity | `ml/predictors/complexity.py` | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | encoder-scored when embedding available; **defect: `inference_method` hardcoded `"heuristic_fallback"` even on the encoder path** (line 62) |
| Ambiguity | `ml/predictors/ambiguity.py` | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | heuristic rules (`moderate`/`clear` conf 0.2–0.5) |
| Memory relevance | `ml/predictors/memory_relevance.py` | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | embedding similarity, conf ≈ 0.58–0.60 |
| Capability hints | `ml/predictors/capability.py` | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | heuristic `candidates`; advisory only |
| Execution topology | `ml/predictors/topology.py` | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | deterministic baseline; config `topology_mode=shadow` |
| Affect / preference / outcome_forecast / behavior_pattern | `ml/predictors/registry_classifier.py` ×4 | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ | `reason=no_active_model` — registry empty |
| Collaboration value / verification value | `PredictionTask` members only | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | no predictor registered; `predict()` returns None |
| `SemanticInterpretation` contract | `contracts.py:67-91` | ✅ | ✅ | ⚠️ half | ✅ | n/a | n/a | ❌ | production populates 5/10 fields (§4) |
| `CalibrationService` | `ml/calibration.py` | ✅ | ✅ | ✅ (consumed by topology + registry_classifier) | ✅ | n/a | never fitted in this deployment | ❌ | Identity/Platt/Isotonic implemented; `fit()` requires ≥2 labels of benchmark pairs |
| Model-assisted memory candidate review | `intelligence_runtime.py:392-424`, `model_memory_candidates.py` | ✅ | ✅ | ❌ **no production dispatch caller** | n/a | n/a | n/a | ❌ | wrapper + tests only; blocked on qualified extraction model (standing) |
| Benchmark runner | `ml/evaluation/runner.py` | ✅ | ✅ | ✅ admin API (`api_routes/admin/training.py:381,421`) | ✅ deps | n/a | n/a | ❌ never run | requires RBAC `TRAINING_EXECUTE` + registered CANDIDATE tenant artifact; `models/registry/benchmark_evidence.sqlite3` does not exist |

**MLModelRegistry:** `models/registry` exists and is **empty** — manifest_count=0; lifecycle states `CANDIDATE/SHADOW/ACTIVE/RETIRED` with zero occupants. Repo-wide census: no `*.joblib`, `*.pkl`, `*.onnx`, or calibration artifacts. `models/transformers` (257 MB) and `models/spacy` (15 MB) are pretrained shared infrastructure, not Karen-trained. `models/audio` (212 MB TTS) is unrelated infra.

---

## 3. Runtime and dependency inventory (live container)

| Dependency | Version | Notes |
|---|---|---|
| spacy | 3.8.11 | `en_core_web_sm` 3.8.0 loaded, no fallback |
| torch | 2.8.0+cpu | CPU-only deployment |
| transformers | 5.27.1 | offline env (`TRANSFORMERS_OFFLINE=true`, `SENTENCE_TRANSFORMERS_OFFLINE=true`, `HF_DATASETS_OFFLINE=1`) |
| sentence_transformers | 6.3.0 | installed; encoder path uses raw transformers DistilBERT |
| scikit-learn | 1.9.1 | sklearn training executor ready |
| numpy | 2.4.6 | — |
| onnxruntime | **absent** | declared export target `onnx` unsupported (workbench honestly lists it unsupported) |
| setfit | **absent** | candidate for Phase C, not installed |
| pgvector (python pkg) | **absent** | DB-side semantic retrieval unaffected in audited paths |

No `KAREN_ML_*` env flags exist; behavior is gated by the config `ml` section: `registry_dir=models/registry`, `topology_enabled=true`, `topology_mode=shadow`, promotion gates `min_samples=50`, `min_gain=0.01`, `max_latency_ms=500`, `max_ece=0.05`.

---

## 4. Predictor execution and fallback evidence (live probes)

Canonical accessor `get_intelligence_runtime()` + `await initialize()`; inputs are the directive's three contextual utterances.

| Input | Intent | Intent conf | Method | Ambiguity |
|---|---|---|---|---|
| "What about mine?" | `information_seeking` | **0.0** | `embedding_similarity` (cos 0.7149, `calibrated=False`) | `moderate` (heuristic 0.30) |
| "Not anymore" | `information_seeking` | **0.0** | `embedding_similarity` | `clear` (heuristic 0.20) |
| "Do it" | `information_seeking` | **0.0** | `embedding_similarity` (cos 0.6486) | `moderate` (heuristic 0.50) |

Full-task sweep: domain → `unknown`; complexity → `simple` conf 0.04–0.06; memory_relevance → `relevant` conf ≈ 0.58; capability → heuristic candidates; topology → `direct` conf 0.50 (`deterministic_baseline`); adaptive four → `unknown`, `reason=no_active_model`.

**Interpretation receipt truth:** `interpretation_confidence` is set only when the intent prediction is non-fallback **and** calibrated (`intelligence_runtime.py:361-371`) — with zero calibrated models it is structurally **None** on every request. Abstention-readiness is built but never exercised with a real calibrated value.

### Defects found during probing

1. **`ComplexityPredictor` provenance receipt bug** — `complexity.py:62` hardcodes `inference_method="heuristic_fallback"` even when the encoder-derived scoring path produced the label (`fallback_used=False`). Receipts misattribute the inference path.
2. **Encoder provenance placeholder** — `model_version='current'` is a placeholder that `IntentPredictor` deliberately blanks (`intent.py:123-125` "Never fabricate or accept placeholder checkpoint provenance"), but the raw encoding still carries it into `semantic_features` paths. Provenance hygiene is inconsistent across consumers.
3. **Pre-existing test failures on pristine main** (this environment): `test_governed_dataset_import.py` ×2 (error-message drift: expected "empty", got "Dataset contains an invalid JSON value"), `test_advanced_training_workbench.py::test_advanced_preflight_rejects_unsupported_engine`. Intelligence suite otherwise: 318 passed, 1 skipped (`peft` absent); `tests/core/intelligence/ml` 223 passed.
4. **`ContinualRetrainingPipeline` is dead with unusable defaults** — `submit_retraining_job` defaults `base_model="base"` (no executor dispatches on that key) and `dataset_version="ml-eval-v1"` (an evaluation-corpus id, not a training dataset). No production caller (§6). Per the V1 mandate this is remove-or-repair, owner decision.
5. **Naming collision** — pre-existing test markers `KCOG-01A2`, `KCOG-01B1..B9`, `KCOG-01C0` in `tests/core/intelligence/ml/` belong to the verification/OPE lineage (`test_governed_confidence_evaluation.py`, `test_verification_policy_evaluation.py`, `test_ope_*.py`). The new initiative's phase letters (A–G) must not be conflated with those markers; this document's phases follow the directive.

---

## 5. Training and benchmark infrastructure inventory

The governed pipeline is **complete and fail-closed**, with zero lifetime usage in this deployment.

| Component | State | Evidence |
|---|---|---|
| sklearn executor (LogisticRegression, held-out macro-F1, HMAC-sealed fit-consumption receipts for tenant scope) | implemented, wired via `TrainingPipeline` dispatch | `training/sklearn_executor.py` |
| spaCy textcat executor (NER deliberately blocked; reload verification) | implemented, wired | `training/spacy_executor.py` |
| temporal executor (Ridge, chronological holdout + embargo) | implemented, wired | `training/temporal_executor.py` |
| transformer LoRA executor (local-only, license-gated, tenant-gated) | implemented, wired; blocked at promotion ("Engine-specific promotion remains blocked until canonical benchmark support exists", `registry.py:107-110`) | `training/transformer_executor.py` |
| job ledger (SQLite CAS claims, leases, state machine) + worker service + opt-in compose `training-worker` profile | implemented, wired (opt-in) | `training/job_ledger.py`, `worker_service.py`, `docker-compose.yml:79-98` |
| dataset import (immutable JSONL, ≤32 MiB/100k rows, tenant-scoped dirs, no-clobber) + CSV adapter | implemented, wired to admin API | `training/dataset_import.py`, `csv_adapter.py` |
| workbench + advanced preflight (dependency/license/sample validation) | implemented, wired | `training/workbench.py`, `advanced_preflight.py` |
| evaluation metrics (macro-F1, ECE, Brier, selective ranking with abstention, Clopper–Pearson bound, latency p50/p95) | implemented | `evaluation/metrics.py` |
| canonical benchmark corpus `ml-eval-v1` — **55 synthetic in-code cases** (intent-001..010, domain-001..010, complexity-001..006, ambiguity-001..006, memory-001..008, cap-001..011, adv-001..004) | implemented | `evaluation/corpus.py` |
| `BenchmarkRunner` (identity mismatch + `fallback_is_not_candidate_evidence` enforcement) + `EvaluationEvidenceStore` (SQLite receipts, replay window) | implemented, wired to admin API; **never executed here** (no CANDIDATE artifact, no evidence DB) | `evaluation/runner.py`, `evaluation/evidence.py` |
| promotion gates (`evaluate_promotion`: ≥50 samples, ≥0.01 macro-F1 gain, ≤500 ms p95, ≤0.05 ECE, zero errors, fallback-rate non-regression) + lifecycle transitions | implemented, wired at `registry.py` | `promotion.py`, `registry.py` |
| shadow evaluation (`ShadowEvaluator`) | implemented, **unwired** (no production caller) | `ml/shadow.py` |
| offline policy evaluation (IPS/SNIPS/doubly-robust, ≥100 verified MODEL_SELECTION observations, `policy_activated: False` always) | implemented, **unwired from runtime** (canonical OPE owner in `core/adaptive/learning/`) | `ml/model_policy_evaluation.py`, `policy_evaluation/*` |
| anti-self-training posture (explicit tenant, scope re-derivation, sealed fit receipts, consent ≠ training authorization) | implemented, tested | `tests/core/learning/test_echo_training_containment.py` et al. |

**Datasets:** the repo contains **zero training corpora**. The only real corpus is `labs/memory/neuro_recall/data/deepresearcher.jsonl` (3,197 QA rows) consumed solely by the neuro_recall lab, not the governed ML pipeline. All training data must be tenant-imported at runtime through the admin API. **The canonical benchmark is the 55-case in-code corpus; no benchmark receipt has ever been recorded.**

**CI coverage:** `training-engine-proof.yml`, `kcm-governance-postgres-proof.yml` (path-guards the training/eval modules), `cognitive-review-postgres-proof.yml`, `medusa-core-ci.yml`, `lora-real-worker-proof.yml` (live-artifact gate). All PR-triggered/workflow_dispatch; no scheduled benchmark runs.

---

## 6. Current classification performance (measured)

- **Trained-model performance: none exists.** No manifest, no artifact, no receipt. Any capability claim beyond this would be fabricated.
- **Heuristic baselines (repo tests, this environment):** curated intent burn set 6/6 via `heuristic_fallback`; noise rejection (gibberish/emoji/blank) correctly not fabricated into intents; intelligence suite 318 passed / 3 pre-existing failures / 1 skipped; ml suite 223 passed.
- **Canonical corpus baseline: not measurable through `BenchmarkRunner` as-is** — the runner enforces `fallback_is_not_candidate_evidence`, so built-in heuristics cannot produce promotion evidence (correct), and no CANDIDATE artifact exists. A measurement-only baseline run against the 55-case corpus requires a small runner-external harness (§9, opportunity 3).
- **Contextual utterances (live):** intent confidence structurally 0.0; labels are template-similarity artifacts; ambiguity heuristics fire without conversational grounding. This is the reproduced intelligence-layer condition behind the KPERSONAL-02 class of consumer incidents.

---

## 7. Contextual interpretation gaps (exact)

1. **G1 — context-blind analysis entry.** `CortexExecutive._analyze_request` → `analyze(text, {"user_id", "session_id"}, tenant_id=...)` (`executive.py:579-583`). No turns, no prior interpretation.
2. **G2 — dead interpretation fields.** The sole production `SemanticInterpretation(...)` construction (`intelligence_runtime.py:372-381`) sets `intent_family`, `requested_profile_attribute`, `ambiguity`, `confidence`, `provenance` — leaving `subject`, `predicate`, `object_text`, `temporal_reference`, `candidate_interpretations`, `evidence_needs` permanently None/empty. Consumers `executive.py:593-599` (evidence needs → memory policy) and `instruction_selection.py:159` read those always-empty values in the live path. Tests construct richer interpretations directly, so the gap is invisible to the suite.
3. **G3 — unused feature carriers.** `IntelligenceFeatures.conversation_features` and `.temporal_features` (`features.py:17-18`) are declared and never populated.
4. **G4 — context exists at the call sites.** CORTEX and the evidence resolver already pass `request.messages` into the narrow deterministic resolver `referenced_profile_attribute(text, messages)` (`executive.py:334`, `evidence_resolver.py:157`, `profile_attribute.py:160-188`) — a fail-closed, assistant-claims-never-facts pattern that handles pronoun/subject-correction follow-ups. The general stack simply does not receive what these call sites already hold.
5. **G5 — temporal semantics floor.** `resolve_temporal_text` (`core/memory/temporal/resolver.py`) resolves today/tomorrow/weekday+clock only; durations and temporary-vs-permanent presence ("been in Nairobi for a couple of weeks") are correctly left unresolved rather than guessed — extending this is Phase C scope, not a wiring fix.
6. **G6 — intent taxonomy is task-oriented.** The 6-template family (problem_solving, decision_making, …) has no conversational-intent families (correction, recall, confirmation, continuation, denial), which is why "Do it" cannot mean *confirmation-of-proposed-action* today.

---

## 8. Ranked implementation opportunities

1. **Wire bounded conversational context into `analyze()` and populate the declared interpretation fields** (G1–G4). Deterministic first; no new model, contract, or authority. Highest value per risk: it converts the dead contract into live receipts and lets existing downstream consumers (memory policy, instruction selection) finally receive non-empty evidence needs. **Selected as the first implementation candidate (§9).**
2. **Provenance receipt hygiene** — fix the complexity `inference_method` defect (§4.1), normalize encoder `model_version` placeholder handling across predictor consumers (§4.2), and resolve the 3 pre-existing dataset-import/workbench test failures with their owner. Small, independent, immediately mergeable.
3. **Measurement-only baseline harness** — run the canonical 55-case corpus against the built-in heuristic/embedding baselines *outside* `BenchmarkRunner`'s promotion path (measurement, not evidence), producing the first recorded macro-F1/ECE/abstention numbers per task. Prerequisite for Phase C comparisons ("preserving the current implementation as a measured baseline").
4. **First governed dataset** — create the versioned intent/discourse/correction dataset (bounded, provenance-backed, train/validation/holdout partitions, dialect variation, out-of-scope cases per CLINC150 practice; **no private conversations**) and import it through the existing tenant-scoped admin API. Prerequisite for any trained head.
5. **Train the first classification heads (Phase C)** — sklearn LogisticRegression over the live 768-d embeddings via the existing executor for intent (extended taxonomy), discourse, ambiguity, subject, memory relevance, temporal interpretation. Benchmarked against opportunity-3 baselines under the existing promotion gates; SetFit/ONNX deferred until benchmarks justify them.
6. **Shadow wiring** — connect `ShadowEvaluator` to candidate rollout measurement (it is built for exactly this); repair or remove `ContinualRetrainingPipeline` dead defaults per the V1 mandate.
7. **Calibration activation** — after the first candidate beats baseline with ≥50 benchmark samples, fit Platt calibrators per task through `CalibrationService.fit` so `interpretation.confidence` becomes a real calibrated value for the first time.

---

## 9. Narrow first implementation candidate

**KCOG-01B.1 — Contextual interpretation wiring (deterministic slice of Phase B).**

Scope:
1. `IntelligenceRuntime.analyze()` gains an optional, bounded `messages: list[dict] | None = None` parameter (recent turns only; explicit size caps; assistant claims never establish facts — reuse the documented rules of `referenced_profile_attribute`).
2. Populate `IntelligenceFeatures.conversation_features` (bounded previous-user-text summary) and, where resolvable, `temporal_features`.
3. Populate the already-declared `SemanticInterpretation` fields deterministically:
   - `subject`: established continuity rules (user vs assistant vs other; only recent user turns establish subject),
   - `evidence_needs`: `("memory",)` when a profile attribute or profile follow-up is resolved (reusing `requested_profile_attribute` + `referenced_profile_attribute` — the exact functions already trusted at `executive.py:334` / `evidence_resolver.py:157`),
   - `temporal_reference`: only what `resolve_temporal_text`-class deterministic parsing can resolve; otherwise stays None,
   - `candidate_interpretations`: populated when the ambiguity predictor reports moderate/ambiguous,
   - `confidence`: unchanged rule (None until a calibrated intent model exists).
4. CORTEX `_analyze_request` passes `request.messages` (already in hand at the call site) as the bounded context.
5. No new predictor, registry, model, or permission. Interpretation remains advisory; RuntimePolicy keeps authorization.

Explicitly out of scope for this slice: neural classification (Phase C), new intent taxonomy labels beyond deterministic detection, temporal duration semantics, memory writes.

**Expected live effect on the audited utterances** (acceptance probes, not fabricated results): "What about mine?" after a favorite-color question → interpretation carries subject=user + `evidence_needs=("memory",)` (memory policy already upgrades recall at `executive.py:597-603` once the signal is non-empty); "Do it" remains abstinent (no fabricated confirmation authority — confirmation stays bound to existing approval contracts); "Not anymore" after a residence statement → candidate_interpretations includes subject-correction without asserting the fact.

---

## 10. Test and integration plan

1. **Unit** — extend `tests/core/intelligence/test_intelligence_runtime.py` and `test_semantic_interpretation_contract.py`; new `test_contextual_interpretation.py`: bounded-context population, field population rules, no-context backward compatibility (default `None` ⇒ byte-identical behavior), assistant-claim exclusion, size-cap enforcement.
2. **CORTEX wiring** — extend `tests/core/runtime/test_discourse_profile_reference.py` patterns to assert `analyze()`-level receipts via `_analyze_request` with real message lists; assert memory-policy upgrade fires from interpretation `evidence_needs` (replacing the always-empty read).
3. **Burn regression** — add the three audited utterances (with and without context) as permanent cases; without context they must remain abstinent (conf None / unknown), with context they must resolve per §9 — no fabricated confidence.
4. **CI** — new tests join `medusa-core-ci.yml` / `training-engine-proof.yml` file lists as appropriate; no gate weakened; existing 3 pre-existing failures tracked with their owner, not silenced here.
5. **Live acceptance (Phase G seed)** — rerun the §4 probe script in `ai-karen-api` on the exact revision after the slice: receipts must show the §9 expected effects; latency budget re-measured (target: no regression beyond noise on the existing per-request path).
6. **Baseline measurement (opportunity 3)** — a standalone measurement script over the `ml-eval-v1` corpus for the built-in baselines, recorded in this document's successor; explicitly not promotion evidence.
7. **KPERSONAL-02** — becomes the first end-to-end consumer scenario for Phase G, per the directive.

---

## 11. Deliverable checklist

- [x] Exact repository and runtime revisions (header).
- [x] Cognitive capability inventory with declared→proven classification (§2).
- [x] Active model and artifact inventory (§2, §3): 2 pretrained shared-infrastructure models live; 0 Karen-trained artifacts; registry empty.
- [x] Predictor execution and fallback evidence (§4) + 4 defects (§4 items 1–4).
- [x] Training and benchmark infrastructure inventory (§5).
- [x] Current classification performance (§6) — honest zeros where nothing exists.
- [x] Contextual interpretation gaps G1–G6 (§7).
- [x] Ranked opportunities (§8).
- [x] Narrow first candidate (§9).
- [x] Test and integration plan (§10).

**PRODUCTION_HOLD remains true.** Nothing in this audit modified source, models, registries, or runtime state.
