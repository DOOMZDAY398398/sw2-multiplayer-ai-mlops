# Multi-Agent Release & Verification Governance Rules

1. **Shared Semantic Patch Line**
   - All workstations share a single active version series (e.g. `0.5.x`) managed transactionally by the station ledger.
   - Major/minor series changes require explicit project-owner approval; automated agents may only register validated patch increments.

2. **Idempotent Fix Registration**
   - After passing targeted verification against the original issue, submit a structured release brief:
     `修复登记 <fix_id> | <component> | <what changed> | <verification scope & result> | <deployment state>`
   - `fix_id` must match `[a-z0-9][a-z0-9._-]{2,79}`. Retrying an interrupted request with the same `fix_id` and payload returns the originally assigned patch version without double-incrementing.
   - Unverified investigations or intermediate debugging attempts are logged as ordinary progress updates rather than patch registrations.

3. **Separation of Concerns & Privacy**
   - Every workstation can read the full ledger, but can only append entries signed by its own Ed25519 device key.
   - Credentials, signing keys, player records, raw logs, and binary save files stay strictly local and are never posted to the journal.
