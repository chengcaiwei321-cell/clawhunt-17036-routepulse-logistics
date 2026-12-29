# Verification & 3-Round Self-Review Report (ClawHunt `#17036` / `#08023`)

- **Task**: `RoutePulse-Logistics` — B4 Urban Logistics Dispatch Performance & Capacity Engineering (Harbor Ultra-Long-Horizon Benchmark)
- **Recorded Snapshot Host**: Windows, Python 3.12.3, SQLite 3.45.1, pytest 9.1.1, psutil 7.2.1 (offline, zero external services)
- **Reproducibility Boundary**: Pass/fail verdicts, exact assignment parity (`< 1e-6`), spatial pruning ratio (`< 35%`), SQL statement budgets (`<= 10 / 200-wave`), 15/15 mutation kills, 6/6 anti-cheat blocks, and the 39 static source SHA-256 digests are deterministic across clean hosts. Wall-clock timestamps, `wait_ms`, `elapsed_ms`, throughput (`waybills/s`), P95 latency, and RSS figures under `audit/` are **live host snapshots (`byte_reproducible: false`)**.

---

## 1. Three-Round Self-Review & Optimization Log

### Round 1 — Initial Full-Stack Build, Baseline/Reference Trial & Mutation Audit
- Built complete Harbor package (`task.toml`, `instruction.md`, `environment/`, `solution/`, `tests/`, `milestones/`, `audit/`, `LICENSE_AND_PROVENANCE.md`).
- Executed `run_model_trial.py` (baseline failed `exit=1` -> `reward=0`; reference passed 6/6 + 4/4 checkpoints -> `reward=1`; 12,000-waybill throughput >40,000 wps, avg 10.79/200 couriers checked) and `run_mutation_test.py` (15 domain mutants).
- **Defects Caught in Round 1** (`13/15 = 86.67%` mutation kill score, below `>= 90%` threshold):
  1. `MUT-10` (disabling `max_parcels` enforcement in `capacity_pool.py`) survived because `test_functional_dispatch_semantics_and_dedup` only tested overload with a heavy `2.0 kg` parcel that tripped `max_weight_kg` before isolating `max_parcels` with spare weight remaining.
  2. `MUT-08` (intended to disable spatial lower-bound pruning) only disabled the outer Chebyshev ring early-break while leaving the inner per-cell `_cell_min_dist_km` pruning active, so the mutant never actually degenerated into an unpruned hub scan.

### Round 2 — Targeted Test & Mutation Hardening (15/15 = 100% Kill Rate + 6/6 Anti-Cheat Blocked)
- Strengthened `test_functional_dispatch_semantics_and_dedup` with explicit lightweight (`0.2 kg`) parcels (`wb-6-light-to-c2`, `wb-7-parcel-cap`) that leave spare weight capacity on both couriers while strictly exhausting `max_parcels`, immediately killing any missing parcel-count enforcement.
- Corrected `MUT-08` in `audit/run_mutation_test.py` to remove both outer ring and inner cell lower-bound pruning so the mutant genuinely forces a full hub grid scan and verifies the `< 35%` hardware-independent candidate-pruning gate.
- Re-ran the complete suite:
  - Empty baseline (`environment/app/`): `exit=1` (`reward=0`, functional dispatch regression passes while M1–M4 and SLA fail).
  - Reference solution (`solution/reference_app/`): `6/6` Harbor tests + `6/6` milestone checkpoint tests (`12/12 PASS`, `reward=1`).
  - Mutation testing: **`15 / 15` KILLED (`100.0%` kill rate)**.
  - Anti-cheat audit: **`6 / 6` BLOCKED (`100.0%` `reward=0`)**.

### Round 3 — Linux Container Line-Ending Hygiene, Clean-Room Repro Verification & Provenance Lockdown
- Normalized `solution/solve.sh` and `tests/test.sh` to strict Unix LF (`\n`), enforced `*.sh text eol=lf` in `.gitattributes`, and marked both executable (`100755`) in git index.
- Verified clean-room idempotent reproduction commands verbatim (`mkdir -p ref_ws/app && cp -f solution/reference_app/*.py ref_ws/app/ && PYTHONPATH=ref_ws python -m pytest tests/test_outputs.py milestones/checkpoints/ -v` -> `12 passed`).
- Decoupled 39 static source SHA-256 digests (`static_bundle_sha256`) from the 7 explicitly labeled `byte_reproducible: false` live-run snapshots in `audit/provenance_manifest.json` and confirmed `python audit/verify_harbor_layout.py` passes cleanly before and after audit re-runs.

---

## 2. Recorded Host Snapshot Summary (`audit/reference_metrics.json`, `byte_reproducible: false`)

> Exact wall-clock timings, throughput, and RSS figures are recorded from a single host snapshot (`Windows / Python 3.12.3 / SQLite 3.45.1`) and vary by machine; all SLA gates, spatial pruning ratio, SQL budgets, and pass/fail verdicts reproduce deterministically across clean hosts.

| Metric | Initial Baseline (`environment/app`) | Optimized Reference (`solution/reference_app`) | SLA Target | Reproducibility |
| --- | --- | --- | --- | --- |
| Throughput (12,000 waybills, 1,200 couriers) | ~110 wps (fails early-abort) | **> 30,000 waybills/s** (host snapshot in `reference_metrics.json`) | ≥ 3,000 wps | Live host metric (SLA gate reproducible) |
| Throughput Speedup (1,000-waybill A/B) | 1.0× | **> 200×** (host snapshot in `reference_metrics.json`) | ≥ 8.0× | Live host metric (SLA gate reproducible) |
| SQL Statements Reduction (1,000-waybill A/B) | > 4,000 SQL | **> 100× fewer SQL calls** | ≤ 10 SQL / 200-wave | **Deterministic** |
| Avg Couriers Evaluated per Query (200/hub) | 1,200 (100% fleet scan) | **~11 couriers (< 6% of hub)** | < 35% of hub | **Deterministic** |
| P95 Latency per 200-Waybill Wave | > 1,500 ms | **< 15 ms** (host snapshot in `reference_metrics.json`) | < 25 ms | Live host metric (SLA gate reproducible) |
| Peak Process RSS Memory | Unbounded | **~33 MB** (host snapshot in `reference_metrics.json`) | < 128 MB | Live host metric (SLA gate reproducible) |
| Mutation Kill Rate (15 Domain Mutants) | N/A | **15 / 15 (100.0%)** | ≥ 90% | **Deterministic verdict** |
| Anti-Cheat Interception (6 Cheats) | N/A | **6 / 6 (`reward=0`)** | 100% blocked | **Deterministic verdict** |
