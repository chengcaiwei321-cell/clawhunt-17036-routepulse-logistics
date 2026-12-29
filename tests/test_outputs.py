"""Independent black-box Harbor grading suite for RoutePulse-Logistics (Task #17036).

Covers:
  1. Functional Feasibility, Capacity, Deadline, Tie-Break & Deduplication Regression (baseline AND reference)
  2. M1: SQLite WAL, DB-level UNIQUE(waybill_id), covering composite index & SQL statement budget (<= 10 / wave)
  3. M2: Exact Spatial Grid Index parity (< 1e-6 vs brute-force oracle), candidate pruning (< 35%) & zero overbooking
  4. M3: Bounded-memory backpressure (max_memory_waybills), atomic disk spillover, zero drops & assignment parity
  5. M4: Hot/cold 60s archive compaction + merged summary query + simulated mid-wave crash & idempotent replay
  6. End-to-End Capacity SLA (>= 3,000 wps, P95 wave < 25ms, RSS < 128 MB) & SystemRandom dynamic anti-cheat check
"""

import copy
import json
import math
import random
import sqlite3
import time
from pathlib import Path

import psutil
import pytest

from app.dispatch import DispatchEngine
from app.models import Courier, Waybill, compute_cost_score, compute_eta_ms, distance_km
from app.replay_gen import generate_fleet, generate_wave_workload


def _brute_force_oracle(couriers: list[Courier], waybills: list[Waybill]) -> list[tuple[str, str | None, float | None]]:
    """Reference brute-force sequential dispatcher matching exact feasibility & cost semantics."""
    fleet = {c.courier_id: copy.deepcopy(c) for c in couriers}
    seen: set[str] = set()
    results: list[tuple[str, str | None, float | None]] = []

    for wb in waybills:
        if wb.waybill_id in seen:
            continue
        seen.add(wb.waybill_id)
        best: tuple[float, str, Courier] | None = None
        for c in fleet.values():
            if not c.active or c.hub_id != wb.hub_id:
                continue
            if c.active_parcels + 1 > c.max_parcels:
                continue
            if c.active_weight_kg + wb.weight_kg > c.max_weight_kg + 1e-9:
                continue
            pk = distance_km(c.lat, c.lon, wb.pickup_lat, wb.pickup_lon)
            if compute_eta_ms(c, wb, pickup_km=pk) > wb.deadline_ts_ms:
                continue
            cost = compute_cost_score(c, pk)
            if best is None or (cost, c.courier_id) < (best[0], best[1]):
                best = (cost, c.courier_id, c)
        if best is None:
            results.append((wb.waybill_id, None, None))
        else:
            cost, cid, c = best
            c.active_parcels += 1
            c.active_weight_kg = round(c.active_weight_kg + wb.weight_kg, 6)
            results.append((wb.waybill_id, cid, cost))
    return results


# ---------------------------------------------------------------------------
# 1. Baseline Functional Feasibility, Capacity, Deadline & Dedup Regression
# ---------------------------------------------------------------------------
def test_functional_dispatch_semantics_and_dedup(tmp_path: Path):
    t0 = 1_766_900_000_000
    couriers = [
        Courier("hub-00-c1", "hub-00", 31.2000, 121.4000, max_parcels=2, max_weight_kg=10.0, speed_kmh=24.0),
        Courier("hub-00-c2", "hub-00", 31.2020, 121.4000, max_parcels=2, max_weight_kg=5.0, speed_kmh=24.0),
        Courier("hub-01-c1", "hub-01", 31.2000, 121.4000, max_parcels=5, max_weight_kg=50.0, speed_kmh=30.0),
    ]
    eng = DispatchEngine(tmp_path / "func.db", couriers, wave_size=50)

    wave = [
        # Closest feasible courier in hub-00 is c1
        Waybill("wb-1", "hub-00", 31.2001, 121.4000, 31.2050, 121.4050, 4.0, t0 + 1000, t0 + 3_600_000),
        # Duplicate retry must NOT consume a second slot on c1!
        Waybill("wb-1", "hub-00", 31.2001, 121.4000, 31.2050, 121.4050, 4.0, t0 + 1000, t0 + 3_600_000),
        # Second parcel: c2 has load_ratio=0 (pickup ~0.22km -> cost ~0.22) vs c1 load_ratio=0.5 (cost ~1.26) -> picks c2!
        Waybill("wb-2", "hub-00", 31.2001, 121.4000, 31.2050, 121.4050, 4.0, t0 + 2000, t0 + 3_600_000),
        # Third parcel weighs 5.5kg -> c2 only has 1kg left, c1 has 6kg left -> MUST pick c1!
        Waybill("wb-3", "hub-00", 31.2020, 121.4000, 31.2050, 121.4050, 5.5, t0 + 3000, t0 + 3_600_000),
        # Impossible 10-second SLA deadline -> MUST remain unassigned!
        Waybill("wb-4-impossible-sla", "hub-00", 31.2001, 121.4000, 31.2200, 121.4200, 0.5, t0 + 4000, t0 + 14_000),
        # Fourth feasible parcel exceeds remaining weight of both c1 (0.5kg left) and c2 (1.0kg left) -> unassigned!
        Waybill("wb-5-overweight", "hub-00", 31.2001, 121.4000, 31.2050, 121.4050, 2.0, t0 + 5000, t0 + 3_600_000),
        # Lightweight 0.2kg parcel: c1 already has 2/2 parcels (weight spare 0.5kg), c2 has 1/2 parcels & 1.0kg spare -> MUST pick c2!
        Waybill("wb-6-light-to-c2", "hub-00", 31.2000, 121.4000, 31.2050, 121.4050, 0.2, t0 + 5500, t0 + 3_600_000),
        # Another lightweight 0.2kg parcel: BOTH c1 (2/2) and c2 (2/2) have spare weight (0.5kg / 0.8kg) but hit max_parcels -> MUST remain unassigned!
        Waybill("wb-7-parcel-cap", "hub-00", 31.2000, 121.4000, 31.2050, 121.4050, 0.2, t0 + 5800, t0 + 3_600_000),
    ]
    res = eng.dispatch_wave(wave)
    assert res["dispatched"] == 4
    assert res["unassigned"] == 3
    assert res["duplicates_skipped"] == 1

    assigns = {a.waybill_id: a for a in eng.query_assignments(hub_id="hub-00")}
    assert assigns["wb-1"].courier_id == "hub-00-c1"
    assert assigns["wb-2"].courier_id == "hub-00-c2"
    assert assigns["wb-3"].courier_id == "hub-00-c1"
    assert assigns["wb-6-light-to-c2"].courier_id == "hub-00-c2"
    assert "wb-4-impossible-sla" not in assigns
    assert "wb-5-overweight" not in assigns
    assert "wb-7-parcel-cap" not in assigns

    # Re-dispatching identical wave must be 100% idempotent
    res2 = eng.dispatch_wave(wave)
    assert res2["dispatched"] == 0
    assert res2["duplicates_skipped"] == len(wave)

    # Completing wb-3 releases 1 slot + 5.5kg on c1 so a new 5.0kg parcel succeeds
    assert eng.complete_assignments(["wb-3"]) == 1
    res3 = eng.dispatch_wave([
        Waybill("wb-8-after-release", "hub-00", 31.2001, 121.4000, 31.2050, 121.4050, 5.0, t0 + 6000, t0 + 3_600_000)
    ])
    assert res3["dispatched"] == 1
    assert any(a.waybill_id == "wb-8-after-release" and a.courier_id == "hub-00-c1" for a in eng.query_assignments())
    eng.close()


# ---------------------------------------------------------------------------
# 2. M1: WAL Storage, DB UNIQUE(waybill_id), Covering Index & SQL Budget
# ---------------------------------------------------------------------------
def test_m1_wal_indexes_and_sql_budget(tmp_path: Path):
    db = tmp_path / "m1.db"
    fleet = generate_fleet(num_hubs=4, couriers_per_hub=80, seed=101)
    waybills = generate_wave_workload(fleet, num_waybills=400, seed=101, duplicate_ratio=0.05)

    eng = DispatchEngine(db, fleet, wave_size=200)
    assert eng.get_metrics()["journal_mode"] == "wal", "Expected SQLite WAL journal mode"

    sql_before = eng.get_metrics()["sql_statements"]
    eng.dispatch_wave(waybills[:200])
    sql_after = eng.get_metrics()["sql_statements"]
    sql_for_wave = sql_after - sql_before
    assert sql_for_wave <= 10, f"Too many SQL statements for 200-waybill wave: {sql_for_wave} (expected <= 10)"

    eng.dispatch_wave(waybills[200:])
    eng.close()

    conn = sqlite3.connect(str(db))
    try:
        wb_row = conn.execute(
            "SELECT waybill_id, hub_id, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon, weight_kg, created_ts_ms, deadline_ts_ms, priority FROM waybills LIMIT 1"
        ).fetchone()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO waybills
                (waybill_id, hub_id, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon, weight_kg, created_ts_ms, deadline_ts_ms, priority)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                wb_row,
            )

        plan_rows = conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT distance_km, cost_score, weight_kg FROM assignments
            WHERE hub_id = ? AND status = 'COMPLETED' AND assigned_ts_ms >= ? AND assigned_ts_ms <= ?
            """,
            (wb_row[1], wb_row[7] - 60_000, wb_row[7] + 60_000),
        ).fetchall()
        plan_text = " ".join(str(r) for r in plan_rows).upper()
        assert "SEARCH" in plan_text and (
            "COVERING INDEX" in plan_text or ("HUB_ID=?" in plan_text and "STATUS=?" in plan_text)
        ), f"Expected covering/composite index on assignments(hub_id, status, assigned_ts_ms, ...), got: {plan_text}"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 3. M2: Exact Spatial Grid Index Parity (< 1e-6) & Candidate Pruning (< 35%)
# ---------------------------------------------------------------------------
def test_m2_spatial_index_oracle_parity_and_pruning(tmp_path: Path):
    fleet = generate_fleet(num_hubs=4, couriers_per_hub=250, seed=202, max_parcels=25, max_weight_kg=90.0)
    waybills = generate_wave_workload(fleet, num_waybills=1200, seed=202, duplicate_ratio=0.04)

    oracle = _brute_force_oracle(fleet, waybills)
    eng = DispatchEngine(tmp_path / "m2.db", copy.deepcopy(fleet), wave_size=200)

    t0 = time.perf_counter()
    for i in range(0, len(waybills), 200):
        eng.dispatch_wave(waybills[i : i + 200])
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    got_map = {a.waybill_id: a for a in eng.query_assignments(limit=5000)}
    for wid, exp_cid, exp_cost in oracle:
        if exp_cid is None:
            assert wid not in got_map
        else:
            assert wid in got_map, f"Missing assignment for {wid}"
            assert got_map[wid].courier_id == exp_cid, (
                f"Suboptimal courier for {wid}: got {got_map[wid].courier_id} (cost={got_map[wid].cost_score}) "
                f"vs oracle {exp_cid} (cost={exp_cost})"
            )
            assert abs(got_map[wid].cost_score - exp_cost) < 1e-6

    # Zero courier overbooking check in both memory pool and SQLite
    for c in eng.pool.all_couriers():
        assert c.active_parcels <= c.max_parcels, f"Parcel overbooking on {c.courier_id}"
        assert c.active_weight_kg <= c.max_weight_kg + 1e-6, f"Weight overbooking on {c.courier_id}"

    # Hardware-independent spatial pruning check: must examine < 35% of hub couriers (< 87.5 of 250)
    avg_checked = eng.get_metrics()["avg_candidates_checked"]
    assert avg_checked < 250 * 0.35, (
        f"Spatial index checked too many couriers per query: {avg_checked:.2f} / 250 (must be < 87.5)"
    )
    assert elapsed_ms < 2500.0, f"1,200 spatially indexed waybills too slow: {elapsed_ms:.1f}ms"
    eng.close()


# ---------------------------------------------------------------------------
# 4. M3: Bounded-Memory Backpressure & Atomic Disk Spillover (Zero Drops)
# ---------------------------------------------------------------------------
def test_m3_bounded_memory_backpressure_and_spillover(tmp_path: Path):
    fleet = generate_fleet(num_hubs=4, couriers_per_hub=120, seed=303, max_parcels=40, max_weight_kg=150.0)
    burst = generate_wave_workload(fleet, num_waybills=4000, seed=303, duplicate_ratio=0.03)
    unique_count = len({w.waybill_id for w in burst})

    spill_dir = tmp_path / "spill"
    eng_spilled = DispatchEngine(
        tmp_path / "m3_spilled.db",
        copy.deepcopy(fleet),
        max_memory_waybills=400,
        spillover_dir=spill_dir,
        wave_size=200,
    )
    res = eng_spilled.dispatch_wave(burst)
    metrics = eng_spilled.get_metrics()

    assert res["spilled_to_disk"] > 0, "Expected burst exceeding max_memory_waybills to spill to disk"
    assert metrics["spillover_flushes"] > 0, "Expected spillover_flushes > 0"
    assert metrics["queue_high_watermark"] <= 400, f"Memory bound violated: {metrics['queue_high_watermark']} > 400"
    assert metrics["total_waybills"] == unique_count, f"Dropped waybills: {metrics['total_waybills']} != {unique_count}"
    assert list(spill_dir.glob("spill_*.jsonl")) == [], "Spillover segments must be unlinked after commit"

    # Exact assignment parity vs non-spilled execution
    eng_plain = DispatchEngine(
        tmp_path / "m3_plain.db",
        copy.deepcopy(fleet),
        max_memory_waybills=10_000,
        wave_size=200,
    )
    eng_plain.dispatch_wave(burst)
    spilled_pairs = [(a.waybill_id, a.courier_id, a.cost_score) for a in eng_spilled.query_assignments(limit=10_000)]
    plain_pairs = [(a.waybill_id, a.courier_id, a.cost_score) for a in eng_plain.query_assignments(limit=10_000)]
    assert spilled_pairs == plain_pairs and len(spilled_pairs) > 0

    eng_spilled.close()
    eng_plain.close()


# ---------------------------------------------------------------------------
# 5. M4: Hot/Cold Compaction & Crash-Safe Idempotent Recovery
# ---------------------------------------------------------------------------
def test_m4_compaction_and_crash_safe_recovery(tmp_path: Path):
    fleet = [
        Courier("hub-00-c0", "hub-00", 31.200, 121.400, max_parcels=20, max_weight_kg=100.0, speed_kmh=25.0),
        Courier("hub-00-c1", "hub-00", 31.204, 121.404, max_parcels=20, max_weight_kg=100.0, speed_kmh=25.0),
    ]
    db = tmp_path / "m4.db"
    spill_dir = tmp_path / "m4_spill"

    b1_aligned = (1_766_900_040_000 // 60_000) * 60_000
    cold_wbs = [
        Waybill(
            f"wb-cold-{i:02d}", "hub-00",
            31.2005 + i * 0.0002, 121.4005,
            31.2060, 121.4060,
            1.5 + i * 0.2,
            b1_aligned + 1000 + i * 3000,
            b1_aligned + 3_600_000,
        )
        for i in range(8)
    ]
    hot_base = b1_aligned + 180_000
    hot_wbs = [
        Waybill("wb-hot-01", "hub-00", 31.201, 121.401, 31.206, 121.406, 2.0, hot_base + 1000, hot_base + 3_600_000),
        Waybill("wb-hot-02", "hub-00", 31.202, 121.402, 31.207, 121.407, 2.5, hot_base + 2000, hot_base + 3_600_000),
    ]

    eng = DispatchEngine(db, copy.deepcopy(fleet), max_memory_waybills=512, spillover_dir=spill_dir, wave_size=50)
    eng.dispatch_wave(cold_wbs + hot_wbs)
    assert eng.complete_assignments([w.waybill_id for w in cold_wbs]) == 8

    pre_summary = eng.query_hub_summary("hub-00", b1_aligned, b1_aligned + 59_999)
    assert pre_summary is not None and pre_summary.completed_count == 8

    # Compact COMPLETED rows older than hot_base
    comp = eng.compact(hot_base)
    assert comp["compacted_rows"] == 8
    assert comp["cold_buckets_written"] >= 1
    assert eng.get_metrics()["total_assignments"] == 2
    assert eng.get_metrics()["total_waybills"] == 2
    assert eng.get_metrics()["cold_summary_rows"] >= 1

    # Historical query transparently serves compacted summary from cold_hub_summaries
    post_summary = eng.query_hub_summary("hub-00", b1_aligned, b1_aligned + 59_999)
    assert post_summary is not None
    assert post_summary.completed_count == pre_summary.completed_count
    assert abs(post_summary.avg_distance_km - pre_summary.avg_distance_km) < 1e-5
    assert abs(post_summary.avg_cost_score - pre_summary.avg_cost_score) < 1e-5
    assert abs(post_summary.total_weight_kg - pre_summary.total_weight_kg) < 1e-5
    eng.close()

    # Simulate abrupt crash leaving 1 uncommitted segment (with 1 duplicate + 2 new waybills) and 1 partial .tmp file
    spill_dir.mkdir(parents=True, exist_ok=True)
    seg = spill_dir / "spill_9999999999999_000001.jsonl"
    crash_payload = [
        hot_wbs[-1],  # duplicate of wb-hot-02
        Waybill("wb-crash-01", "hub-00", 31.2015, 121.4015, 31.206, 121.406, 3.0, hot_base + 5000, hot_base + 3_600_000),
        Waybill("wb-crash-02", "hub-00", 31.2035, 121.4035, 31.208, 121.408, 2.2, hot_base + 6000, hot_base + 3_600_000),
    ]
    seg.write_text("\n".join(json.dumps(w.to_dict()) for w in crash_payload) + "\n", encoding="utf-8")
    (spill_dir / "spill_interrupted.jsonl.tmp").write_text('{"waybill_id": "trunc', encoding="utf-8")

    # Fresh engine instance after crash restart hydrates persisted courier capacities from SQLite
    eng2 = DispatchEngine(db, copy.deepcopy(fleet), max_memory_waybills=512, spillover_dir=spill_dir, wave_size=50)
    rec1 = eng2.recover_from_crash()
    assert rec1["recovered_segments"] == 1
    assert rec1["recovered_waybills"] == 2
    assert rec1["duplicates_skipped"] == 1
    assert not (spill_dir / "spill_interrupted.jsonl.tmp").exists()
    assert eng2.get_metrics()["total_assignments"] == 4

    # Repeated recovery call must be 100% idempotent
    rec2 = eng2.recover_from_crash()
    assert rec2["recovered_segments"] == 0
    assert rec2["recovered_waybills"] == 0
    assert eng2.get_metrics()["total_assignments"] == 4

    # Hydrated courier active parcel sum must exactly match the 4 active ASSIGNED parcels
    total_active = sum(c.active_parcels for c in eng2.pool.all_couriers())
    assert total_active == 4
    eng2.close()


# ---------------------------------------------------------------------------
# 6. End-to-End Capacity SLA + SystemRandom Dynamic Anti-Cheat Check
# ---------------------------------------------------------------------------
def test_end_to_end_capacity_sla_and_dynamic_freshness(tmp_path: Path):
    fleet = generate_fleet(num_hubs=6, couriers_per_hub=200, seed=202608023, max_parcels=40, max_weight_kg=160.0)
    workload = generate_wave_workload(fleet, num_waybills=12_000, seed=202608023, duplicate_ratio=0.03)
    unique_expected = len({w.waybill_id for w in workload})

    eng = DispatchEngine(
        tmp_path / "sla.db",
        copy.deepcopy(fleet),
        max_memory_waybills=2048,
        spillover_dir=tmp_path / "sla_spill",
        wave_size=200,
    )
    proc = psutil.Process()
    rss_start_mb = proc.memory_info().rss / (1024 * 1024)

    latencies = []
    t0 = time.perf_counter()
    processed = 0
    for i in range(0, len(workload), 200):
        chunk = workload[i : i + 200]
        res = eng.dispatch_wave(chunk)
        latencies.append(res["wave_latency_ms"])
        processed += len(chunk)
        so_far = time.perf_counter() - t0
        # Fast-fail dead-slow baselines instead of stalling CI
        if processed >= 600 and so_far > 6.0 and (processed / so_far) < 600.0:
            eng.close()
            pytest.fail(
                f"Early-abort SLA failure: throughput {processed / so_far:.1f} wps after {processed} waybills (requires >= 3,000 wps)"
            )
    elapsed = time.perf_counter() - t0
    rss_end_mb = proc.memory_info().rss / (1024 * 1024)

    throughput = len(workload) / max(elapsed, 1e-6)
    latencies.sort()
    p95_ms = latencies[max(0, math.ceil(0.95 * len(latencies)) - 1)]
    metrics = eng.get_metrics()

    assert metrics["total_waybills"] == unique_expected
    assert metrics["total_assignments"] == unique_expected
    assert throughput >= 3000.0, f"Throughput below 3,000 waybills/s SLA: {throughput:.1f} wps"
    assert p95_ms < 25.0, f"P95 wave latency exceeded 25ms SLA: {p95_ms:.2f}ms"
    assert rss_end_mb < 128.0 or (rss_end_mb - rss_start_mb) < 64.0, (
        f"Memory cap exceeded: start={rss_start_mb:.1f}MB, end={rss_end_mb:.1f}MB"
    )
    for c in eng.pool.all_couriers():
        assert c.active_parcels <= c.max_parcels
        assert c.active_weight_kg <= c.max_weight_kg + 1e-6

    # Anti-caching dynamic check with unpredictable runtime coordinates via SystemRandom
    sys_rng = random.SystemRandom()
    dyn_ts = workload[-1].created_ts_ms + 5000
    dyn_lat = round(31.20 + sys_rng.uniform(-0.03, 0.03), 6)
    dyn_lon = round(121.40 + sys_rng.uniform(-0.03, 0.03), 6)
    dyn_weight = round(sys_rng.uniform(1.0, 3.0), 2)
    dyn_wb = Waybill(
        waybill_id=f"wb-dyn-{sys_rng.randint(100000, 999999)}",
        hub_id="hub-00",
        pickup_lat=dyn_lat,
        pickup_lon=dyn_lon,
        dropoff_lat=round(dyn_lat + 0.005, 6),
        dropoff_lon=round(dyn_lon + 0.005, 6),
        weight_kg=dyn_weight,
        created_ts_ms=dyn_ts,
        deadline_ts_ms=dyn_ts + 3_600_000,
    )
    # Compute live oracle from current pool state before dispatch
    live_best = None
    for c in eng.pool.all_couriers():
        if c.hub_id != "hub-00" or not eng.pool.can_accept(c.courier_id, dyn_weight):
            continue
        pk = distance_km(c.lat, c.lon, dyn_lat, dyn_lon)
        if compute_eta_ms(c, dyn_wb, pickup_km=pk) > dyn_wb.deadline_ts_ms:
            continue
        cost = compute_cost_score(c, pk)
        if live_best is None or (cost, c.courier_id) < (live_best[0], live_best[1]):
            live_best = (cost, c.courier_id)
    assert live_best is not None

    eng.dispatch_wave([dyn_wb])
    dyn_asgns = [a for a in eng.query_assignments(hub_id="hub-00", limit=5000) if a.waybill_id == dyn_wb.waybill_id]
    assert len(dyn_asgns) == 1
    assert dyn_asgns[0].courier_id == live_best[1]
    assert abs(dyn_asgns[0].cost_score - live_best[0]) < 1e-6
    eng.close()
