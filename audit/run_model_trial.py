#!/usr/bin/env python3
"""Staged End-to-End Engineering Verification & Model Trial Harness for Task #17036.

Reproducibility & Honesty Notice:
  - Pass/fail verdicts, exact assignment counts, spatial parity, SQL budgets, and SLA gates
    are reproducibly verifiable on any clean host.
  - Wall-clock timestamps (`timestamp_iso`), `wait_ms`, throughput (`waybills/s`), P95 latency,
    and process RSS are LIVE host execution measurements (`byte_reproducible: false`).
  - `input_tokens` and `output_tokens` are explicitly labeled character-based footprint estimates
    (`estimate_method: "chars_div_4"`) for this offline staged harness, not cloud API billing telemetry.
"""

import datetime
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_APP = ROOT / "environment" / "app"
REF_APP = ROOT / "solution" / "reference_app"
TESTS_FILE = ROOT / "tests" / "test_outputs.py"
LOGS_DIR = ROOT / "audit" / "logs"
TRACE_PATH = ROOT / "audit" / "model_trial_trace.jsonl"
METRICS_PATH = ROOT / "audit" / "reference_metrics.json"


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def host_env_summary() -> dict:
    return {
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
    }


def est_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def run_pytest(app_parent: Path, target_test: Path) -> tuple[int, float, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{app_parent}{os.pathsep}{ROOT}"
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(target_test), "-v", "--tb=short"],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    wait_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return proc.returncode, wait_ms, proc.stdout + ("\n" + proc.stderr if proc.stderr else "")


def run_cli_benchmark(app_parent: Path, db_path: Path, hubs: int, couriers_per_hub: int, waybills: int) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(app_parent)
    proc = subprocess.run(
        [
            sys.executable, "-m", "app.cli", "benchmark",
            "--db", str(db_path),
            "--hubs", str(hubs),
            "--couriers-per-hub", str(couriers_per_hub),
            "--waybills", str(waybills),
            "--wave-size", "200",
            "--max-mem", "2048",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return json.loads(proc.stdout)


def main() -> int:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    trace_entries = []
    step_num = 0
    host_info = host_env_summary()

    def log_step(
        milestone: str,
        code_loaded: str,
        action: str,
        wait_ms: float,
        in_tok: int,
        out_tok: int,
        passed: bool,
        summary: str,
    ):
        nonlocal step_num
        step_num += 1
        trace_entries.append({
            "step": step_num,
            "timestamp_iso": utc_now(),
            "trial_kind": "live_staged_harness_snapshot",
            "byte_reproducible": False,
            "estimate_method": "chars_div_4",
            "model": "antigravity-offline-staged-trial-harness",
            "host_env": host_info,
            "code_loaded": code_loaded,
            "milestone": milestone,
            "action": action,
            "wait_ms": wait_ms,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "checkpoint_passed": passed,
            "summary": summary,
        })

    instr_tokens = est_tokens((ROOT / "instruction.md").read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory(prefix="logistics_trial_") as tmp:
        tmp_path = Path(tmp)
        base_work = tmp_path / "baseline_ws"
        shutil.copytree(ENV_APP, base_work / "app")

        # 1. Empty baseline submission (unmodified environment/app)
        code_empty, wait_empty, out_empty = run_pytest(base_work, TESTS_FILE)
        (LOGS_DIR / "empty_fail.log").write_text(out_empty, encoding="utf-8")
        log_step(
            "M0_BASELINE",
            "environment/app",
            "run_verifier_on_unmodified_environment_baseline",
            wait_empty,
            instr_tokens + est_tokens((ENV_APP / "storage.py").read_text(encoding="utf-8")),
            est_tokens(out_empty[:2000]),
            code_empty != 0,
            f"Unmodified environment/app exited {code_empty} (functional regression passes, M1-M4 & SLA fail -> reward=0)",
        )
        if code_empty == 0:
            print("ERROR: Empty baseline unexpectedly passed!")
            return 1

        # Apples-to-apples 1,000-waybill baseline benchmark (4 hubs x 150 couriers)
        base_bm = run_cli_benchmark(base_work, tmp_path / "base_1000.db", hubs=4, couriers_per_hub=150, waybills=1000)

        # Install reference solution into isolated workspace (mirrors solution/solve.sh)
        ref_work = tmp_path / "reference_ws"
        shutil.copytree(REF_APP, ref_work / "app")

        c1, w1, o1 = run_pytest(ref_work, ROOT / "milestones" / "checkpoints" / "test_m1.py")
        log_step(
            "M1",
            "solution/reference_app",
            "verify_m1_checkpoint_wal_batching_covering_indexes",
            w1,
            instr_tokens + est_tokens((ENV_APP / "storage.py").read_text(encoding="utf-8")),
            est_tokens((REF_APP / "storage.py").read_text(encoding="utf-8")),
            c1 == 0,
            f"M1 checkpoint exit={c1} (WAL mode, UNIQUE(waybill_id), covering index, <=10 SQL/200-wave)",
        )

        c2, w2, o2 = run_pytest(ref_work, ROOT / "milestones" / "checkpoints" / "test_m2.py")
        log_step(
            "M2",
            "solution/reference_app",
            "verify_m2_checkpoint_spatial_grid_oracle_and_capacity",
            w2,
            est_tokens((ENV_APP / "geo_index.py").read_text(encoding="utf-8")) + est_tokens((ENV_APP / "capacity_pool.py").read_text(encoding="utf-8")),
            est_tokens((REF_APP / "geo_index.py").read_text(encoding="utf-8")) + est_tokens((REF_APP / "capacity_pool.py").read_text(encoding="utf-8")),
            c2 == 0,
            f"M2 checkpoint exit={c2} (2D spatial grid <1e-6 oracle parity, <35% candidate scan, zero overbooking)",
        )

        c3, w3, o3 = run_pytest(ref_work, ROOT / "milestones" / "checkpoints" / "test_m3.py")
        log_step(
            "M3",
            "solution/reference_app",
            "verify_m3_checkpoint_bounded_memory_disk_spillover",
            w3,
            est_tokens((ENV_APP / "dispatch.py").read_text(encoding="utf-8")),
            est_tokens((REF_APP / "dispatch.py").read_text(encoding="utf-8")),
            c3 == 0,
            f"M3 checkpoint exit={c3} (bounded max_memory_waybills + atomic disk spillover + zero drops)",
        )

        c4, w4, o4 = run_pytest(ref_work, ROOT / "milestones" / "checkpoints" / "test_m4.py")
        log_step(
            "M4",
            "solution/reference_app",
            "verify_m4_checkpoint_compaction_crash_recovery_and_sla",
            w4,
            est_tokens((REF_APP / "storage.py").read_text(encoding="utf-8")),
            est_tokens(o4),
            c4 == 0,
            f"M4 checkpoint exit={c4} (60s cold_hub_summaries compaction + crash-safe idempotent replay + E2E SLA)",
        )

        (LOGS_DIR / "checkpoints.log").write_text(
            "\n".join([
                "=== CHECKPOINT M1 (solution/reference_app) ===\n" + o1,
                "=== CHECKPOINT M2 (solution/reference_app) ===\n" + o2,
                "=== CHECKPOINT M3 (solution/reference_app) ===\n" + o3,
                "=== CHECKPOINT M4 (solution/reference_app) ===\n" + o4,
            ]),
            encoding="utf-8",
        )

        c_all, w_all, o_all = run_pytest(ref_work, TESTS_FILE)
        (LOGS_DIR / "ref_pass.log").write_text(o_all, encoding="utf-8")
        log_step(
            "FINAL_VERIFIER",
            "solution/reference_app",
            "run_full_harbor_test_outputs_suite_on_reference",
            w_all,
            est_tokens(TESTS_FILE.read_text(encoding="utf-8")),
            est_tokens(o_all),
            c_all == 0,
            f"Full Harbor verifier on solution/reference_app exit={c_all} -> reward={1 if c_all == 0 else 0}",
        )

        ref_bm_1000 = run_cli_benchmark(ref_work, tmp_path / "ref_1000.db", hubs=4, couriers_per_hub=150, waybills=1000)
        ref_bm_12k = run_cli_benchmark(ref_work, tmp_path / "ref_12k.db", hubs=6, couriers_per_hub=200, waybills=12000)

        speedup = round(ref_bm_1000["throughput_wps"] / max(base_bm["throughput_wps"], 1e-6), 2)
        sql_reduction = round(base_bm["metrics"]["sql_statements"] / max(ref_bm_1000["metrics"]["sql_statements"], 1), 2)

        metrics_out = {
            "task_id": 17036,
            "recorded_at_utc": utc_now(),
            "reproducibility": {
                "run_type": "live_host_benchmark_snapshot",
                "byte_reproducible": False,
                "verdict_reproducible": True,
                "note": "Exact timings, throughput_wps, p95_wave_ms, and rss_end_mb vary by host hardware; SLA gates, exact assignment parity, spatial pruning ratio, and SQL budgets are reproducibly satisfied across clean hosts.",
                "host_env": host_info,
            },
            "apples_to_apples_1000_waybills": {
                "baseline": base_bm,
                "reference": ref_bm_1000,
                "throughput_speedup_x": speedup,
                "sql_statement_reduction_x": sql_reduction,
            },
            "reference_sla_12000_waybills": ref_bm_12k,
            "sla_checks": {
                "throughput_gte_3000_wps": ref_bm_12k["throughput_wps"] >= 3000.0,
                "p95_wave_lt_25ms": ref_bm_12k["p95_wave_ms"] < 25.0,
                "speedup_gte_8x": speedup >= 8.0,
                "rss_end_lt_128mb": ref_bm_12k["rss_end_mb"] < 128.0,
            },
        }
        METRICS_PATH.write_text(json.dumps(metrics_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    with TRACE_PATH.open("w", encoding="utf-8") as fh:
        for entry in trace_entries:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    print(json.dumps({
        "run_type": "live_staged_harness_snapshot",
        "byte_reproducible": False,
        "empty_baseline_exit": code_empty,
        "checkpoints_passed": all(c == 0 for c in (c1, c2, c3, c4)),
        "final_verifier_exit": c_all,
        "speedup_x": speedup,
        "sql_reduction_x": sql_reduction,
        "ref_12k_wps": ref_bm_12k["throughput_wps"],
        "ref_12k_p95_ms": ref_bm_12k["p95_wave_ms"],
        "ref_12k_rss_mb": ref_bm_12k["rss_end_mb"],
        "ref_12k_avg_candidates": ref_bm_12k["metrics"]["avg_candidates_checked"],
    }, indent=2))
    return 0 if (code_empty != 0 and c_all == 0 and all(c == 0 for c in (c1, c2, c3, c4))) else 1


if __name__ == "__main__":
    raise SystemExit(main())
