# KPROV-01D.2 — Canonical shared credential resolution

Source baseline: `53205cc4bd665bbe4ebfef7c64b69716327be0c2`. Production HOLD. This slice changes the existing
provider configuration owner and settings ingress; no new credential store.

- Replace route-local secret name table and normalization fallback with the exact
  registered ProviderAuthentication.api_key_env_var. Same resolution for settings
  presence and canonical runtime reads. Do not infer readiness from a saved key.
- Remove the environment-to-memory startup cache from the config manager. A
  nonempty deployment environment value is the current override; UI mutation
  refuses to change or clear it. Otherwise use existing encrypted SecretManager.
- Reject ambiguous existing names (including disabled registrations), unsafe names,
  unsupported schemes and malformed mutations. New custom registrations use a
  reserved reversible exact-ID encoding, avoiding hyphen/underscore aliasing.
  Existing custom config names are not silently migrated or deleted.
- Preflight before other settings writes, recheck at the mutation owner and
  compare the actual local secret readback. Failure is not success or rollback;
  companion settings/secret operations remain nontransactional.
- OAuth configuration is not proof of an implemented credential resolver.

Proof candidates are appended to the existing Main Quality
`tests/api_routes/test_model_settings_ollama_discovery.py` suite: current env
replacement/removal, managed rotation and local clear, correct custom name,
ambiguous owners, invalid operations, readback mismatch and preflight denial.
The existing failed-persistence test retains its 503/no workspace mutation
assertion with a realistic registered credential binding.

Outstanding security boundaries: SecretManager startup migration copies
missing legacy files on each initialization, so local deletion does not prove
restart erasure. Existing encrypted secret and metadata writes are separate;
cross-process writes, durable erasure, in-flight requests, previously retained
legacy auth adapters, vendor key revocation, endpoint pinning for saved keys,
and provider configuration mutation/secret ownership across workers are not
certified. Do not expose personal credential submission or claim verified
revocation/rotation across all paths yet. Legacy private helper removed from
settings (no call within inspected module); broad external import search was
not reliable, so full CI remains required. No actual keys or persisted user
secrets changed. No runtime or browser test executed locally.

Related #1580 and #1581 share files at separate hunks; preserve their exact
heads and reconcile against whichever merges first. This is not integrated
acceptance evidence.

## Post-merge tenant denial regression repair

Pinned main: `d1b6be9b3f2e3d93e72916bcff2ec2e12655f9ef`. PR #1582 merged externally before its
independent P2 test finding could be addressed. The tenant denial regression
still patched the retired settings-route secret manager import, so pytest
would fail at fixture setup rather than exercise the authorization boundary.
Retarget the spy to the existing encrypted SecretManager module, retain the
provider/configuration/persistence/projection denial spies and 404/503/redaction
assertions, and also exercise shared API-key save and clear requests. Add the
existing tenant workspace settings contract suite to Main Quality without
removing any existing invocation. This is a test and CI repair, not a runtime
authorization change. Tests require exact-head CI; no local execution or
production acceptance claimed. Production HOLD remains in force.
