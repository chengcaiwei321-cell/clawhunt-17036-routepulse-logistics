#!/usr/bin/env python3
"""Mutation Testing Suite (15 Logistics-Dispatch Domain Mutants) for Task #17036.

Injects each mutant into an isolated copy of solution/reference_app/, runs tests/test_outputs.py,
and asserts >= 90% mutation kill score. Saves full results to audit/mutation_report.json.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REF_APP = ROOT / "solution" / "reference_app"
TESTS_FILE = ROOT / "tests" / "test_outputs.py"
REPORT_PATH = ROOT / "audit" / "mutation_report.json"

MUTANTS = [
    (
        "MUT-01",
        "storage.py",
        "Revert SQLite journal_mode from WAL back to DELETE",
        'self._exec("PRAGMA journal_mode=WAL;")',
        'self._exec("PRAGMA journal_mode=DELETE;")',
    ),
    (
        "MUT-02",
        "storage.py",
        "Drop DB-level UNIQUE constraint on waybills.waybill_id",
        "waybill_id TEXT NOT NULL UNIQUE,",
        "waybill_id TEXT NOT NULL,",
    ),
    (
        "MUT-03",
        "storage.py",
        "Remove composite covering index idx_assign_hub_status_ts_cost",
        "CREATE INDEX IF NOT EXISTS idx_assign_hub_status_ts_cost\n            ON assignments(hub_id, status, assigned_ts_ms, cost_score, distance_km, weight_kg);",
        "SELECT 1;",
    ),
    (
        "MUT-04",
        "storage.py",
        "Replace batched executemany waybill insert with per-row INSERT loop",
        """                cur = self._execmany(
                    \"\"\"
                    INSERT OR IGNORE INTO waybills
                    (waybill_id, hub_id, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon, weight_kg, created_ts_ms, deadline_ts_ms, priority)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    \"\"\",
                    [
                        (
                            w.waybill_id, w.hub_id, w.pickup_lat, w.pickup_lon,
                            w.dropoff_lat, w.dropoff_lon, w.weight_kg,
                            w.created_ts_ms, w.deadline_ts_ms, w.priority,
                        )
                        for w in new_waybills
                    ],
                )""",
        """                for w in new_waybills:
                    cur = self._exec(
                        "INSERT OR IGNORE INTO waybills (waybill_id, hub_id, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon, weight_kg, created_ts_ms, deadline_ts_ms, priority) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (w.waybill_id, w.hub_id, w.pickup_lat, w.pickup_lon, w.dropoff_lat, w.dropoff_lon, w.weight_kg, w.created_ts_ms, w.deadline_ts_ms, w.priority),
                    )""",
    ),
    (
        "MUT-05",
        "storage.py",
        "Skip deleting compacted raw assignments in compact()",
        'del_cur = self._exec(\n                "DELETE FROM assignments WHERE status = \'COMPLETED\' AND assigned_ts_ms < ?",\n                (cutoff_ts_ms,),\n            )\n            deleted_rows = del_cur.rowcount if del_cur.rowcount >= 0 else len(rows)',
        "deleted_rows = len(rows)",
    ),
    (
        "MUT-06",
        "storage.py",
        "Break cold_hub_summaries historical lookup (always return zeros)",
        "    def fetch_cold_summary(self, hub_id: str, start_ts_ms: int, end_ts_ms: int) -> tuple[int, float, float, float]:\n        b_start = (start_ts_ms // 60_000) * 60_000",
        "    def fetch_cold_summary(self, hub_id: str, start_ts_ms: int, end_ts_ms: int) -> tuple[int, float, float, float]:\n        return 0, 0.0, 0.0, 0.0\n        b_start = (start_ts_ms // 60_000) * 60_000",
    ),
    (
        "MUT-07",
        "geo_index.py",
        "Truncate spatial ring expansion prematurely at ring 1 (misses lower-cost neighbor)",
        "if best is not None and ring >= 2 and (ring - 1) * s > best[0] + 1e-9:",
        "if best is not None and ring >= 1:",
    ),
    (
        "MUT-08",
        "geo_index.py",
        "Disable spatial ring and cell lower-bound pruning (forces scanning full hub grid)",
        """        for ring in range(0, max_ring + 1):
            # Exact Euclidean ring lower bound: any cell at Chebyshev ring r has dist >= (r - 1) * s
            if best is not None and ring >= 2 and (ring - 1) * s > best[0] + 1e-9:
                break

            if ring == 0:
                ring_coords = [(qgx, qgy)]
            else:
                ring_coords = []
                x_lo, x_hi = qgx - ring, qgx + ring
                y_lo, y_hi = qgy - ring, qgy + ring
                for gx in range(x_lo, x_hi + 1):
                    ring_coords.append((gx, y_lo))
                    ring_coords.append((gx, y_hi))
                for gy in range(y_lo + 1, y_hi):
                    ring_coords.append((x_lo, gy))
                    ring_coords.append((x_hi, gy))

            for cgx, cgy in ring_coords:
                bucket = cells.get((cgx, cgy))
                if not bucket:
                    continue
                if best is not None and self._cell_min_dist_km(qx, qy, cgx, cgy) > best[0] + 1e-9:
                    continue""",
        """        for ring in range(0, max_ring + 1):
            if ring == 0:
                ring_coords = [(qgx, qgy)]
            else:
                ring_coords = []
                x_lo, x_hi = qgx - ring, qgx + ring
                y_lo, y_hi = qgy - ring, qgy + ring
                for gx in range(x_lo, x_hi + 1):
                    ring_coords.append((gx, y_lo))
                    ring_coords.append((gx, y_hi))
                for gy in range(y_lo + 1, y_hi):
                    ring_coords.append((x_lo, gy))
                    ring_coords.append((x_hi, gy))

            for cgx, cgy in ring_coords:
                bucket = cells.get((cgx, cgy))
                if not bucket:
                    continue""",
    ),
    (
        "MUT-09",
        "geo_index.py",
        "Skip SLA deadline feasibility check (assigns impossible deadlines)",
        "if eta > waybill.deadline_ts_ms:\n                        continue",
        "if False and eta > waybill.deadline_ts_ms:\n                        continue",
    ),
    (
        "MUT-10",
        "capacity_pool.py",
        "Disable courier max_parcels limit check (allows parcel overbooking)",
        "if c.active_parcels + 1 > c.max_parcels:\n            return False",
        "if False:\n            return False",
    ),
    (
        "MUT-11",
        "capacity_pool.py",
        "Disable courier max_weight_kg limit check (allows weight overbooking)",
        "if c.active_weight_kg + weight_kg > c.max_weight_kg + 1e-9:\n            return False",
        "if False:\n            return False",
    ),
    (
        "MUT-12",
        "models.py",
        "Corrupt load-balance penalty weight in compute_cost_score (2.5 -> 0.0)",
        "return round(pickup_km * 1.0 + load_ratio * 2.5, 6)",
        "return round(pickup_km * 1.0 + load_ratio * 0.0, 6)",
    ),
    (
        "MUT-13",
        "dispatch.py",
        "Disable disk spillover backpressure under burst exceeding max_memory_waybills",
        "if len(mem_queue) < self.max_memory_waybills and not spill_paths and not spill_buf:",
        "if True:",
    ),
    (
        "MUT-14",
        "dispatch.py",
        "Skip DB existing-waybill deduplication lookup before dispatching",
        "existing_ids = self.storage.find_existing_waybills([w.waybill_id for w in candidates])",
        "existing_ids = set()",
    ),
    (
        "MUT-15",
        "dispatch.py",
        "Disable crash-recovery spillover segment replay in recover_from_crash()",
        'segments = sorted(self.spillover_dir.glob("spill_*.jsonl"))',
        "segments = []",
    ),
]


def run_one_mutant(mut_id: str, rel_file: str, desc: str, target: str, replacement: str) -> dict:
    with tempfile.TemporaryDirectory(prefix=f"logi_{mut_id}_") as tmp:
        tmp_path = Path(tmp)
        app_dst = tmp_path / "app"
        shutil.copytree(REF_APP, app_dst)
        fpath = app_dst / rel_file
        src = fpath.read_text(encoding="utf-8")
        if target not in src:
            raise RuntimeError(f"{mut_id}: target snippet not found in {rel_file}")
        fpath.write_text(src.replace(target, replacement, 1), encoding="utf-8")

        env = os.environ.copy()
        env["PYTHONPATH"] = str(tmp_path)
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", str(TESTS_FILE), "-q", "--tb=line"],
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        killed = proc.returncode != 0
        failed_tests = re.findall(r"FAILED\s+\S+::(\w+)", proc.stdout + "\n" + proc.stderr)
        return {
            "id": mut_id,
            "file": rel_file,
            "description": desc,
            "killed": killed,
            "exit_code": proc.returncode,
            "elapsed_ms": elapsed_ms,
            "failed_tests": sorted(set(failed_tests)),
        }


def main() -> int:
    results = []
    for m in MUTANTS:
        r = run_one_mutant(*m)
        results.append(r)
        status = "KILLED" if r["killed"] else "SURVIVED"
        print(f"  [{status:8s}] {r['id']} ({r['file']}): {r['description']} -> failed={r['failed_tests']} ({r['elapsed_ms']}ms)")

    total = len(results)
    killed = sum(1 for r in results if r["killed"])
    kill_rate = round((killed / total) * 100.0, 2) if total else 0.0
    report = {
        "task_id": 17036,
        "reproducibility": {
            "run_type": "live_mutation_test_snapshot",
            "byte_reproducible": False,
            "verdict_reproducible": True,
            "note": "elapsed_ms varies by host hardware; mutant kill/survive verdicts and failed_tests are deterministic on clean runs.",
        },
        "total_mutants": total,
        "killed": killed,
        "survived": total - killed,
        "kill_rate_pct": kill_rate,
        "threshold_pct": 90.0,
        "passed": kill_rate >= 90.0,
        "mutants": results,
    }
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"total": total, "killed": killed, "kill_rate_pct": kill_rate, "passed": report["passed"]}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
