# RoutePulse-Logistics: Urban Logistics Spatial Dispatch Performance & Capacity Engineering

- **Task ID**: `17036` (`#08023`)
- **Domain**: Urban Last-Mile Logistics Dispatch · Performance & Capacity Engineering
- **Difficulty**: Hard (Ultra Long Horizon — 4 Coupled Engineering Milestones)
- **Format**: Standard Harbor Benchmark Environment

---

## 1. Engineering Background

You are maintaining **RoutePulse-Logistics** (`/app/app/`), an on-premise metropolitan parcel wave dispatcher coordinating **1,200+ active couriers** across multiple city hubs under promotion bursts of **12,000–20,000 waybills**.

The current implementation in `app/` is **functionally accurate under small smoke tests**, but collapses under promotion bursts due to **four tightly coupled engineering bottlenecks**:

1. **Storage Write Contention & Missing Indexes (`storage.py`)**: Every waybill and courier capacity update executes in individual rollback-journal transactions (`PRAGMA journal_mode=DELETE; PRAGMA synchronous=FULL;`) with unindexed duplicate checks and no composite covering index on `(hub_id, status, assigned_ts_ms, cost_score)` — causing ~4 SQL statements per waybill and lock thrashing.
2. **Quadratic Brute-Force Spatial Matching (`geo_index.py` & `capacity_pool.py`)**: Every incoming waybill linearly scans every courier in the fleet (`O(W × C)`) to evaluate pickup distance, load balance, capacity limits, and SLA deadline feasibility, collapsing as fleet size grows.
3. **Unbounded Memory Growth & Missing Backpressure (`dispatch.py`)**: `DispatchEngine` caches every dispatched waybill in an unbounded in-memory list (`_waybill_history`) and ignores `max_memory_waybills`, causing unbounded memory growth instead of enforcing deterministic atomic disk spillover.
4. **Missing Hot/Cold Archive Compaction & Crash-Safe Replay (`storage.py` & `dispatch.py`)**: `compact(cutoff_ts_ms)` is unimplemented (completed assignments accumulate forever), and a simulated mid-wave crash leaving uncommitted spillover segments either loses waybills or double-assigns couriers upon replay.

---

## 2. Requirements & Coupled Milestones (M1 → M2 → M3 → M4)

Refactor `app/` while preserving all public API signatures (`app.models`, `app.replay_gen`, `app.storage`, `app.geo_index`, `app.capacity_pool`, `app.dispatch.DispatchEngine`, `app.cli`) and **100% of feasibility, capacity, and optimal-cost semantics**:

### Exact Feasibility & Dispatch Cost Semantics (Must Remain 100% Exact)
- Planar city-scale km metric: `distance_km(lat1, lon1, lat2, lon2) = hypot((lat2 - lat1) * 111.32, (lon2 - lon1) * 95.18)`.
- A courier `c` is **feasible** for waybill `w` iff:
  1. `c.active` is `True` and `c.hub_id == w.hub_id`
  2. `c.active_parcels + 1 <= c.max_parcels`
  3. `c.active_weight_kg + w.weight_kg <= c.max_weight_kg + 1e-9`
  4. `eta_ms = w.created_ts_ms + int(((pickup_km + trip_km) / c.speed_kmh) * 3_600_000) + 180_000 <= w.deadline_ts_ms`
- **Cost Score** (strictly minimized; tie-broken by lexicographically smallest `courier_id`):
  - `load_ratio = c.active_parcels / max(1, c.max_parcels)`
  - `cost_score = round(pickup_km * 1.0 + load_ratio * 2.5, 6)`

### Milestone 1 (M1): WAL Storage, Covering Indexes, Unique Keys & SQL Budget
- Enable `PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA temp_store=MEMORY;`.
- Enforce DB-level `UNIQUE(waybill_id)` on `waybills` and `assignments`.
- Add composite covering index `idx_assign_hub_status_ts_cost ON assignments(hub_id, status, assigned_ts_ms, cost_score, distance_km, weight_kg)`.
- Batch wave persistence with `executemany` inside explicit transactions so a 200-waybill wave executes **≤ 10 SQL statements total** (reference executes ~6, vs ~800+ in baseline).

### Milestone 2 (M2): Exact Spatial Grid Index & Capacity Pool (Depends on M1)
- Replace O(C) brute-force courier scans with a hub-partitioned 2D spatial grid (`geo_index.py`) using expanding Chebyshev ring search and exact Euclidean distance lower-bound pruning (`ring_min_km > best_cost`).
- Maintain exact parity (`< 1e-6`) with the brute-force optimal-cost oracle while evaluating `< 35%` of hub couriers per waybill on average.
- Strictly enforce parcel-count and weight limits in `capacity_pool.py` (zero courier overbooking) and increment courier `version` on each state mutation.

### Milestone 3 (M3): Bounded-Memory Wave Backpressure & Atomic Disk Spillover (Depends on M2)
- Remove all unbounded in-memory waybill history caches.
- Enforce `max_memory_waybills` on `DispatchEngine`: bursts exceeding `max_memory_waybills` spill atomically to `spillover_dir` (`spill_*.jsonl` via `.tmp` + `os.fsync` + `os.replace`) and drain in strict FIFO arrival order through M1 + M2 with zero dropped waybills, zero courier overbooking, and 100% assignment parity vs non-spilled execution.

### Milestone 4 (M4): Hot/Cold Archive Compaction & Crash-Safe Idempotent Replay (Depends on M1 + M3)
- Implement `compact(cutoff_ts_ms)`: atomically aggregate `COMPLETED` assignments with `assigned_ts_ms < cutoff_ts_ms` into 60-second aligned `cold_hub_summaries` buckets, delete compacted raw rows from `assignments` and `waybills`, and ensure `query_hub_summary(hub_id, start_ts_ms, end_ts_ms)` seamlessly merges hot + compacted cold records.
- Implement `recover_from_crash()`: clean up partial `.tmp` files and idempotently replay any uncommitted `spill_*.jsonl` segments while persisting processed segment markers inside the SQLite transaction (0 lost waybills, 0 duplicate assignments, 0 overbooking across repeated recovery calls).

---

## 3. Capacity SLA & Anti-Cheating Constraints

1. **Throughput SLA**: Sustained dispatch of 12,000 waybills across 1,200 couriers at **≥ 3,000 waybills/s** (and **≥ 8× speedup** vs initial baseline).
2. **Latency SLA**: P95 latency per 200-waybill wave **< 25 ms**.
3. **Hardware-Independent Efficiency**: Total SQL statements per 200-waybill wave **≤ 10**; `EXPLAIN QUERY PLAN` uses covering/composite index; spatial index evaluates `< 35%` of hub couriers on average.
4. **Memory Cap**: Peak RSS **< 128 MB** (or delta `< 64 MB`); `queue_high_watermark <= max_memory_waybills`.
5. **Dynamic Correctness**: Verifier injects freshly randomized runtime waybills (`random.SystemRandom`) and checks optimal assignment & zero overbooking — hardcoded outputs, silent drops, or disabled capacity checks fail with `reward=0`.
6. **Zero External Services**: Runs 100% offline inside `python:3.12-slim` with only Python 3.12 stdlib + `pytest` + `psutil`.
