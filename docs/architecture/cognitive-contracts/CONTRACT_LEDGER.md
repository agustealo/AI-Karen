# Cognitive Contract Ledger

Audit date: 2026-08-24
Scope: `core/memory/`, `core/neuro_recall/`, `core/personalization/`, `core/reasoning/`, `core/context/`, `core/adaptive/`, `core/cortex/`

## Public Contract Inventory

| Concept                  | Canonical owner        | Definition location | Consumers                              | Duplicate?             | Action       |
| ------------------------ | ---------------------- | ------------------- | -------------------------------------- | ---------------------- | ------------ |
| ReasoningDepth           | reasoning/meta         | reasoning/meta/contracts.py:51 | meta, cortex, KIRE                      | yes (cortex/contracts.py:24) | converge     |
| ClaimStatus              | memory                 | memory/contracts.py:27 | memory, belief, cortex                  | yes (reasoning/belief/contracts.py:32) | canonicalize |
| EvidenceType             | reasoning/belief       | reasoning/belief/contracts.py:68 | belief, goals                           | yes (personalization/goals/contracts.py:173) | converge     |
| GoalState                | personalization/goals  | personalization/goals/contracts.py:57 | cortex, goals                           | yes (personalization/contracts.py UserGoalStatus) | converge     |
| VerificationDepth        | cortex/behavior        | cortex/behavior/contracts.py:65 | behavior, KIRE                          | yes (reasoning/meta/contracts.py ReasoningDepth used) | canonicalize |
| Confidence               | belief                 | reasoning/belief/contracts.py: ConfidenceMetrics | meta, cortex, adaptive                  | overloaded (30+ float fields) | split        |
| Salience                 | adaptive/salience      | adaptive/salience/contracts.py:9 | context, memory, goals, cortex          | no                     | keep         |
| GoalSnapshot             | personalization/goals  | personalization/goals/contracts.py:373 | cortex, adaptive                        | no (exists as GoalSnapshot) | keep         |
| MemoryStatus             | memory/types           | memory/types/base.py:94 | memory, cortex                          | no                     | keep         |
| PreferenceState          | personalization        | personalization/contracts.py:45 | personalization, adaptive               | no                     | keep         |
| BehaviorType             | cortex/behavior        | cortex/behavior/contracts.py:9 | cortex, adaptive                        | no                     | keep         |
| SuggestionFeedbackType   | adaptive               | adaptive/contracts.py:61 | adaptive, suggestions                   | yes (adaptive/suggestions/contracts.py:14) | converge     |
| LearningScope            | adaptive/learning      | adaptive/learning/experience/contracts.py:32 | adaptive learning                       | no                     | keep         |
| OutcomeStatus            | adaptive/learning      | adaptive/learning/experience/contracts.py:44 | adaptive learning                       | no                     | keep         |
| RelationshipType         | personalization        | personalization/contracts.py:137 | personalization, cortex                 | no                     | keep         |
| EvidenceStrength         | reasoning/belief       | reasoning/belief/contracts.py:90 | belief, meta                            | no                     | keep         |
| MetaStatus               | reasoning/meta         | reasoning/meta/contracts.py:21 | meta, CORTEX                            | no                     | keep         |
| UserGoalStatus           | personalization        | personalization/contracts.py:86 | personalization, goals                  | yes (personalization/goals/contracts.py GoalState) | converge     |

## Duplicate Enum Classification

| Enum name                | Locations | Classification       | Canonical owner        | Action                          |
| ------------------------- | --------- | --------------------- | ---------------------- | ------------------------------- |
| ReasoningDepth            | reasoning/meta, cortex | IDENTICAL_DUPLICATE | reasoning contracts | Re-export from reasoning during COG-CLOSE-1 |
| ClaimStatus               | memory, reasoning/belief | SEMANTICALLY_DIFFERENT | memory | Canonicalize in memory; belief imports |
| EvidenceType              | reasoning/belief, personalization/goals | IDENTICAL_DUPLICATE | reasoning/belief | Re-export from belief during COG-CLOSE-1 |
| GoalState / UserGoalStatus | personalization/goals, personalization | SEMANTICALLY_DIFFERENT | personalization/goals | Converge during COG-CLOSE-1; GoalState is richer |
| SuggestionFeedbackType    | adaptive, adaptive/suggestions | IDENTICAL_DUPLICATE | adaptive | Remove duplicate from suggestions during COG-CLOSE-1 |
| DriftState / DriftStatus  | personalization, adaptive/drift | SEMANTICALLY_DIFFERENT | adaptive/drift | Keep separate; rename personalization DriftState to PreferenceDriftState |
| ContradictionSeverity     | reasoning, cortex/behavior | IDENTICAL_DUPLICATE (both have LOW/MEDIUM/HIGH/CRITICAL) | reasoning | Re-export from reasoning during COG-CLOSE-1 |

## Concept Boundaries

| Concept                  | Current boundary problem | Recommended fix |
| ------------------------- | ----------------------- | --------------- |
| reasoning depth           | Defined in meta, duplicated in cortex | Single source in reasoning contracts; cortex imports |
| confidence                | 30+ float fields named `confidence` across domains | Split into typed confidence dataclasses per domain |
| verification requirement  | Independent logic in meta and behavior | Meta recommends; behavior decides; single VerificationRequirement contract |
| salience                  | Clean boundary; adaptive owns it | Keep |
| goal snapshot             | GoalSnapshot exists in goals | Export through personalization contracts to cortex |

## KOSA-01B.2A.2C: Core capability ranking evidence (2026-11-30)

**Status: OBSERVED_DIAGNOSTIC; semantic fitness HOLD; no CORTEX activation.**
Owner: IntelligenceRuntime / MLRuntime / CapabilityPredictor; advisory ranking
of enabled core ML definitions only. Operational routes, plugins, health and
authorization remain owned by their existing runtime contracts.

[PR #1455](https://github.com/agustealo/AI-Karen/pull/1455),
exact candidate head `39e68ab07afa4b706ae815dc14e8230514154a1b`.
[Training Engine Proof run 46569266225](https://github.com/agustealo/AI-Karen/actions/runs/46569266225),
job 142376009801 succeeded; artifact 15450195175.
Observed run ID `17d9fa0f1860433ca3c1fb93622f7836`.
Dataset `core-capability-ranking-v1`, 16 synthetic curated cases, 13 with
nonempty relevant sets, 3 ambiguous/out-of-catalog cases. These are not an
independently reviewed holdout or proof of training disjointness.

- CPU DistilBERT, reported model `distilbert-base-uncased`, version `current`;
  fixture revision `12040accade4e8a0f71eabdb258fecc2e7e948be`.
- Registry-format observed artifact SHA-256
  `85a629bb563460819a19652b7a3d489218b2dc6f6ce64a612fec1b044ca75dab`
  matched the fixture baseline at start/end; same encoder instance and
  completion readiness observed. This is not loaded-weight attestation.
- Coverage 16/16; top-1 8/13 (0.6153846154); recall@3 0.8076923077;
  MRR 0.7481684982; unavailable rate 0/16; all 3 ambiguity/out-of-catalog
  cases ranked; mean top-two margin 0.0252236643.
- Analysis latency p50 609.163346 ms, p95 663.530417 ms on this runner.
  This is end-to-end analysis time, not isolated incremental ranking cost.
- Ordinary analysis reported ranking not requested. No authorization,
  promotion, calibrated confidence or immutable revision was claimed.
- Observed errors include summary and drafting ranked as safety
  classification, intent and read-aloud ranked as speech transcription,
  and timer request ranked as transcription despite being outside the core
  catalog. Raw similarity is insufficient for routing or abstention.

Next gate: preserve this baseline; evaluate semantic-specific alternatives
through the existing encoder/model registry, on separately reviewed calibration
and held-out cases, including negative/ambiguous requests, paraphrases and
multi-capability cases. Report coverage, selective error, ranking and latency
without tuning thresholds against this diagnostic and then calling it held-out
proof. Keep explicit internal demand, default OFF, and RuntimePolicy authority.
No promotion or production release until independent evidence and applicable
exact-head acceptance are complete.
