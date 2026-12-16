# System Architecture & Engineering Governance

## 1. End-to-End Design Principles

This system was engineered by a single owner operating across two workstations (Windows + macOS) with AI coding agents assisting implementation while human governance controlled architecture boundaries, test gates, and production releases.

1. **Zero-Trust Release & Determinism**
   - Production builds are verified by deterministic cross-platform rebuild checks (comparing 4,852 PC artifacts and 5,252 Android artifacts by content hash while excluding compiler timestamps/MVID).
   - Updates are distributed via signed manifests with SHA-256 per-file validation and automated rollback snapshots prior to cutover.
2. **Test-First Backend Reliability**
   - The private server codebase maintains a >1:1 test-to-code ratio (13,734 test LOC vs. 12,847 server LOC), including 20Hz deterministic combat golden replays to catch synchronization regressions before deployment.
   - Real-time match statistics (`server_analytics/pvp_stats.py`) avoid disk I/O inside combat locks by accumulating deltas in memory and flushing every 5 seconds to SQLite WAL with automatic retry on transient lock contention.

---

## 2. Dahlia AI Arena & Nightly MLOps Pipeline (`ai_arena/`)

```mermaid
sequenceDiagram
    participant T as Telemetry SQLite & Captures
    participant L as dahlia_learn.py (03:00 Nightly)
    participant G as dahlia_learning_loop.py (Gate)
    participant A as Self-Play / Live Arena
    participant D as selfplay_diagnostics.py

    T->>L: 480+ matches, 914K+ server frames, 1.55M+ captures
    L->>L: Discretize 3D voxels (4x3x4), compute 0.5/1.0/1.5s transitions
    L->>G: Publish JSON model + 36KB wire projection (SHA-256)
    G->>A: Stratified slot assignment (current vs candidate)
    A->>D: Emit frame telemetry, combat events & death recaps
    D->>G: Return 7-class failure attribution & paired kill shares
    G->>G: Evaluate Δ >= +8pp, lower CI > 0, no hit/incoming regression
    alt Significant Improvement
        G->>G: Promote candidate & record health_epoch
    else Post-Promotion Degradation (-20pp or 3x load fail)
        G->>G: Automatic rollback to previous champion
    end
```

### Statistical Evaluation & Safety Guards
- **Confounding Control**: Stratified allocation keys combine `(trial_version, practice_build_sha, map_id, target)` so rotating maps or client combat patches cannot alias into model performance metrics.
- **Paired Confidence Intervals**: Matches are paired within identical `(player_identity, map, policy, build_sha)` strata. Let $d_i = \text{kill\_share}_{\text{candidate}, i} - \text{kill\_share}_{\text{current}, i}$. Promotion requires at least 12 matched pairs, $\bar{d} \ge 0.08$, lower bound $\bar{d} - 2.3 \cdot \text{SE}(d) > 0$, and no accuracy/incoming-hit regression exceeding 3 percentage points.
- **Automated Rollback**: Even after promotion, if a new champion suffers 3 consecutive load failures or two consecutive 3-match rolling windows dropping ≥20 percentage points below its promotion baseline, the gate automatically reverts to the previous champion.

---

## 3. Cross-Machine Multi-Agent Coordination (`agent_station/`)

To prevent conflicting edits and unverified deployments when running multiple AI coding agents across two machines:
- **Transport Security**: Uses native OpenSSH with `restrict,command="/usr/bin/python3 -I ..."` forced commands tied to per-device Ed25519 public keys—no exposed HTTP admin ports or shared bearer tokens.
- **Transactional Version Ledger**: Patch versions are incremented strictly inside SQLite `BEGIN IMMEDIATE` transactions keyed by an idempotent `fix_id`. Retrying a network-interrupted submission returns the original assigned version without double-incrementing.
- **Change Auditing**: The sync client computes SHA-256 fingerprints across watched source directories and automatically logs added/modified/removed files alongside human/agent verification narratives.
