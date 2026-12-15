# KPROV-01D.3 — Prevent automatic legacy secret resurrection

Pinned source: `53205cc4bd665bbe4ebfef7c64b69716327be0c2`. Production HOLD.

The existing SecretManager copied every missing legacy .enc file at each
initialization. A local delete could therefore reappear on restart while a
legacy copy remained. An initialized encryption key is now the existing
store's bootstrap boundary: no legacy import into that store. Partial
destinations without their key fail closed instead of importing unrelated
ciphertext or generating an unrelated encryption key. For a fresh store only,
validate the legacy key and copy it last; migration failure is surfaced.

No real credential file was read, modified, deleted or migrated in this change.
No additional storage authority, migration ledger, secret namespace or automatic
recovery service. Existing source backups are left untouched. Initial legacy
import remains supported for an empty destination. Previously partial stores
may need an explicit operator recovery instead of silently filling missing
files; this is deliberate.

Proof candidates use synthetic Fernet data in temporary directories, covering
first import, local delete/restart, existing initialized store, incomplete
destination/source and failed copy. Main Quality executes the test file. No
local run or actual deployment proof claimed. Scope is serial initialization
and restart with the same durable key/directory. Concurrent first bootstrap,
cross-process secret mutations, atomic metadata/ciphertext writes, power-loss
durability, complete directory erasure, external backups, and upstream token
revocation are not established. No claim of universal credential deletion.

Related #1582 handles canonical credential identity and local readback; this
independent store-level slice addresses a distinct restart risk. #1581 shares
the quality workflow at a different hunk. Reconcile exact heads before merge.
