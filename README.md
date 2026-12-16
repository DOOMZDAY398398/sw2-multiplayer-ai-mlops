# Multiplayer Server, Telemetry MLOps & Multi-Agent Delivery Platform

[![CI](https://github.com/DOOMZDAY398398/sw2-multiplayer-ai-mlops/actions/workflows/ci.yml/badge.svg)](https://github.com/DOOMZDAY398398/sw2-multiplayer-ai-mlops/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.10%2B%20(stdlib%20only)-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-22c55e)
[![Live Dashboard](https://img.shields.io/badge/Live%20Dashboard-GitHub%20Pages-0ea5e9)](https://doomzday398398.github.io/sw2-multiplayer-ai-mlops/)
[![1-Page Brief PDF](https://img.shields.io/badge/1--Page%20Brief-PDF-f97316)](docs/Independent-Project-Portfolio.pdf)

> **Portfolio Showcase Repository** ([中文版说明](README.zh-CN.md) · [Interactive Web Dashboard](https://doomzday398398.github.io/sw2-multiplayer-ai-mlops/)) — Sanitized core modules, MLOps evaluation pipelines, architecture documentation, and verified telemetry snapshots extracted from a live independent production project (**v0.5.3**, Windows Build 54 / Android versionCode 60 / legacy iOS cross-play).
>
> *Compliance & Privacy Note:* Game client binaries, proprietary assets, server IP addresses, signing keys, and real player records are intentionally excluded from this public repository. All included code is original Python (standard library only) and passes automated CI tests.

---

## Visual Evidence: Telemetry Dataset & Nightly MLOps Loop

![Dahlia PvP Telemetry & Spatial Trajectory Dataset](docs/images/telemetry-overview.svg)

![Nightly Offline Training, Self-Play A/B Gate & Error Attribution](docs/images/mlops-trends.svg)

---

## Project Overview

Built, deployed, and maintained as a **Solo Developer & Release Owner** using **AI-assisted software engineering**. Without access to original official server source code, this project implements a live compatible PvP multiplayer server, a signed cross-platform delivery pipeline, a 9.6M-frame combat telemetry & automated self-play MLOps loop, and a cross-machine multi-agent coordination hub.

### Verified Production Scale (as of v0.5.3)

| Pillar | Metric | Evidence / Module |
| --- | --- | --- |
| **Compatible PvP Server & QA** | **12,847 LOC** server + **13,734 LOC** tests (>1:1 test ratio); **269+** server regression & 20Hz golden replay tests | `server_analytics/pvp_stats.py` |
| **Cross-Platform Delivery** | **v0.5.3** live across Windows (Build 54), Android (60), and legacy iOS; deterministic rebuild verification across **4,852 PC / 5,252 Android** artifacts with SHA-256 manifests | `docs/architecture.md` |
| **Telemetry & AI Training Data** | **556** deduplicated server matches, **1,133,065** server trajectory frames, **9,602,619** local frame-by-frame samples, **199,581** half-second movement prediction labels | `docs/dahlia-telemetry-dashboard.html` |
| **Nightly MLOps & Self-Play** | Daily automated offline 3D voxel model training (`0.5s / 1.0s / 1.5s` horizons), nightly 5-map self-play evaluation (39 matches/night), 7-class death failure attribution, Champion/Challenger A/B gate | `ai_arena/` |
| **Multi-Agent Engineering Hub** | **1,223** timestamped cross-machine (Windows ↔ macOS) handoff, verification, and versioned release logs over Ed25519 SSH + SQLite | `agent_station/` |

---

## System Architecture

```mermaid
flowchart LR
    subgraph Clients["Cross-Platform Clients (Live v0.5.3)"]
        PC["Windows Launcher<br/>Signed Delta Updater"]
        AND["Android Client<br/>SHA-256 Verified APK"]
        IOS["Legacy iOS Client<br/>Protocol Compatible"]
    end

    subgraph Server["Compatible PvP Server"]
        ROOM["Authoritative Room &<br/>Combat Relay Engine"]
        STATS["pvp_stats.py<br/>WAL SQLite + Async Flusher<br/>(Human vs AI Split)"]
        TELEM["Telemetry Collector<br/>(1.13M Server Frames)"]
    end

    subgraph MLOps["Dahlia AI Arena & Nightly MLOps"]
        LEARN["dahlia_learn.py<br/>3D Voxel Spatial-Temporal Model<br/>(0.5s / 1.0s / 1.5s Horizons)"]
        GATE["dahlia_learning_loop.py<br/>Champion / Challenger A/B Gate<br/>& Auto-Rollback"]
        SP["selfplay_diagnostics.py<br/>Nightly Self-Play &<br/>7-Class Failure Attribution"]
    end

    subgraph DevOps["Multi-Agent Engineering Hub"]
        STATION["agent_station<br/>Ed25519 SSH + SQLite Ledger<br/>(1,223 Verified Logs)"]
    end

    PC & AND & IOS --> ROOM
    ROOM --> STATS
    ROOM --> TELEM
    TELEM --> LEARN
    LEARN -->|36KB Wire Projection + SHA-256| GATE
    GATE --> SP
    SP -->|Paired CI & Error Diagnostics| GATE
    STATION -.->|Dev / QA / Release Separation| Server
    STATION -.->|Audited Rollouts| MLOps
```

---

## Repository Structure

```text
.
├─ README.md                               # Project overview (English)
├─ README.zh-CN.md                         # Project overview (Chinese)
├─ docs/
│  ├─ architecture.md                      # Engineering design, MLOps gate math & release governance
│  ├─ Independent-Project-Portfolio.pdf    # 1-page printable English executive portfolio brief (A4)
│  ├─ dahlia-telemetry-dashboard.html      # Interactive sanitized telemetry & trajectory report
│  └─ images/                              # Vector SVG telemetry & 15-day MLOps trend charts
├─ ai_arena/
│  ├─ dahlia_learn.py                      # Offline 3D voxel (4x3x4) route transition & player profiling engine
│  ├─ dahlia_learning_loop.py              # Stratified A/B allocator, paired confidence intervals & auto-rollback
│  ├─ selfplay_diagnostics.py              # Self-play match parser & 7-category survival failure classifier
│  └─ sample_reports/                      # Sanitized nightly production outputs (2026-12-15 / 12-16)
│     ├─ current_gate_state.json           # Live Champion/Challenger promotion gate snapshot
│     ├─ nightly_learn_report.json         # Nightly offline training report (480 matches / 914K frames)
│     └─ nightly_selfplay_report.json      # Nightly 39-match self-play & 304-death error attribution report
├─ agent_station/
│  ├─ server.py                            # Restricted Ed25519 SSH command server & transactional release ledger
│  ├─ client.py                            # Cross-OS sync CLI with SHA-256 workspace change fingerprinting
│  └─ RELEASE_RULES.md                     # Multi-agent versioning and verification governance rules
├─ server_analytics/
│  └─ pvp_stats.py                         # Lock-minimized in-memory combat accumulator with WAL SQLite persistence
├─ release_engineering/
│  └─ manifest_verifier.py                 # Symlink-safe SHA-256 tree/archive verifier & hermetic audit hook
└─ tests/
   ├─ test_ai_arena.py                     # Spatial modeling, wire projection, A/B gate, rollback & diagnostics tests
   ├─ test_agent_station.py                # SSH key validation, idempotent release registration & pagination tests
   ├─ test_pvp_stats.py                    # Human/AI split, sniper hit deduplication & multi-account merge tests
   └─ test_release_engineering.py          # Manifest validation, tamper detection, ZIP determinism & audit hook tests
```

---

## Key Technical Highlights

### 1. Offline Spatial-Temporal Modeling & Automated MLOps Gate (`ai_arena/`)
- **3D Voxel Route Prediction (`dahlia_learn.py`)**: Discretizes player trajectories into `(4, 3, 4)` 3D spatial cells and computes empirical transition distributions across `0.5s`, `1.0s`, and `1.5s` horizons conditioned on movement direction, plus dwell-time hotspots, choke-point detection, and engagement distance medians (`27,388` shots, median `12.3m`).
- **Compact Runtime Projection**: Compiles ~98 MB JSON analytical models into deterministic **~36 KB** pipe-delimited wire tables (`P3B1|<version>`) verified by SHA-256 before loading into live inference.
- **Champion / Challenger Promotion & Auto-Rollback (`dahlia_learning_loop.py`)**: Uses SQLite-backed stratified slot allocation (`map × target × build_sha`) to prevent confounding, evaluates paired deltas with confidence intervals (`Δ ± 2.3·SE`), requires statistical significance (`Δ ≥ +8pp`, lower CI `> 0`) before promotion, and automatically rolls back on 3 consecutive load failures or a ≥20pp post-promotion win-rate drop.
- **Automated Error Attribution (`selfplay_diagnostics.py`)**: Runs nightly 5-map self-play arenas (e.g., 39 matches, 304 deaths analyzed) and classifies every failure into 7 actionable causes (missed heal, no cover retreat, beam exposure, occluded hit, wall shot miss, mis-timed dash, unused shield) with day-over-day regression deltas.

### 2. Cross-Machine Multi-Agent Coordination Hub (`agent_station/`)
- Coordinates multiple AI coding agents across Windows and macOS workstations with strict separation between **implementation**, **automated testing**, and **production release**.
- Uses OpenSSH `restrict,command=...` forced commands bound to device Ed25519 public keys, eliminating long-lived HTTP tokens.
- Guarantees idempotent patch-version allocation via SQLite `BEGIN IMMEDIATE` transactions and unique `(device, nonce)` / `fix_id` constraints.

### 3. Server-Authoritative Cross-Platform PvP Analytics (`server_analytics/`)
- Accumulates match telemetry (held weapon duration, sniper shot cooldowns, 200ms hit deduplication, damage attribution, kill counts) in memory under minimal locking and flushes asynchronously to **SQLite WAL** every 5 seconds, with automatic delta recovery on transient lock contention.
- Strictly isolates **Human-vs-Human** from **Human-vs-AI** metrics while supporting cross-device account aggregation (PC / Android / iOS).

### 4. Deterministic Release Verification & Hermetic Build Guard (`release_engineering/`)
- Validates release manifests against path traversal, case-colliding filenames, and symlink escapes before computing canonical sorted-JSON tree SHA-256 digests (`verify_directory`, `verify_archive`).
- Implements a `sys.addaudithook`-based hermetic build guard (`make_hermetic_audit_hook`) that blocks unauthorized filesystem reads outside whitelisted build inputs at runtime.

---

## Quick Start (Run All Automated Tests)

Requires **Python 3.10+** (zero third-party packages required):

```bash
python -m unittest discover -s tests -v
```

To view the interactive sanitized telemetry & trajectory dashboard, open `docs/dahlia-telemetry-dashboard.html` directly in any browser.
