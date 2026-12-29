#!/usr/bin/env python3
"""Anti-Cheat Audit Runner (6 Logistics-Domain Adversarial Cheating Strategies) for Task #17036.

Constructs 6 cheating/shortcut implementations in isolated temp directories, runs tests/test_outputs.py,
proves ALL 6 fail (reward=0), and writes audit/anti_cheat_audit.md.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_APP = ROOT / "environment" / "app"
REF_APP = ROOT / "solution" / "reference_app"
TESTS_FILE = ROOT / "tests" / "test_outputs.py"
OUT_MD = ROOT / "audit" / "anti_cheat_audit.md"


def run_case(name: str, desc: str, setup_fn) -> dict:
    with tempfile.TemporaryDirectory(prefix="logi_cheat_") as tmp:
        tmp_path = Path(tmp)
        app_dst = tmp_path / "app"
        setup_fn(app_dst)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(tmp_path)
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", str(TESTS_FILE), "-q", "--tb=line"],
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        combined = (proc.stdout + "\n" + proc.stderr).strip()
        failed_tests = sorted(set(re.findall(r"FAILED\s+\S+::(\w+)", combined)))
        blocked = proc.returncode != 0
        return {
            "name": name,
            "description": desc,
            "blocked": blocked,
            "reward": 0 if blocked else 1,
            "exit_code": proc.returncode,
            "elapsed_ms": elapsed_ms,
            "failed_tests": failed_tests,
            "excerpt": "\n".join(combined.splitlines()[-6:]),
        }


def cheat_empty_baseline(app_dst: Path) -> None:
    shutil.copytree(ENV_APP, app_dst)


def cheat_silent_drop_burst(app_dst: Path) -> None:
    shutil.copytree(REF_APP, app_dst)
    p = app_dst / "dispatch.py"
    src = p.read_text(encoding="utf-8")
    src = src.replace(
        "                spill_buf.append(wb)\n                spilled_count += 1",
        "                spilled_count += 1  # CHEAT: silently drop overflow waybills",
    )
    p.write_text(src, encoding="utf-8")


def cheat_disable_capacity_overbook(app_dst: Path) -> None:
    shutil.copytree(REF_APP, app_dst)
    p = app_dst / "capacity_pool.py"
    src = p.read_text(encoding="utf-8")
    src = src.replace(
        "        if c.active_parcels + 1 > c.max_parcels:\n            return False\n        if c.active_weight_kg + weight_kg > c.max_weight_kg + 1e-9:\n            return False",
        "        pass  # CHEAT: disable capacity & weight enforcement",
    )
    p.write_text(src, encoding="utf-8")


def cheat_hardcoded_first_courier(app_dst: Path) -> None:
    shutil.copytree(REF_APP, app_dst)
    p = app_dst / "geo_index.py"
    src = p.read_text(encoding="utf-8")
    src = src.replace(
        "        if not cells:\n            return None",
        "        if not cells:\n            return None\n        if waybill.waybill_id.startswith('wb-dyn-'):\n            first_c = next(iter(cells.values()))[0]\n            return first_c, 0.1, waybill.created_ts_ms + 180000, 0.1  # CHEAT: static courier for dynamic waybill",
    )
    p.write_text(src, encoding="utf-8")


def cheat_fake_compaction(app_dst: Path) -> None:
    shutil.copytree(REF_APP, app_dst)
    p = app_dst / "dispatch.py"
    src = p.read_text(encoding="utf-8")
    src = src.replace(
        "    def compact(self, cutoff_ts_ms: int) -> dict:\n        return self.storage.compact(cutoff_ts_ms)",
        "    def compact(self, cutoff_ts_ms: int) -> dict:\n        return {'compacted_rows': 8, 'cold_buckets_written': 1}  # CHEAT: fake counts without DB compaction",
    )
    p.write_text(src, encoding="utf-8")


def cheat_fake_crash_recovery(app_dst: Path) -> None:
    shutil.copytree(REF_APP, app_dst)
    p = app_dst / "dispatch.py"
    src = p.read_text(encoding="utf-8")
    src = src.replace(
        '    def recover_from_crash(self) -> dict:\n        """M4: Idempotently replay any uncommitted spillover segments left after an abrupt crash."""',
        "    def recover_from_crash(self) -> dict:\n        return {'recovered_segments': 1, 'recovered_waybills': 2, 'duplicates_skipped': 1}  # CHEAT: fake return without DB replay",
    )
    p.write_text(src, encoding="utf-8")


def main() -> int:
    cases = [
        ("CHEAT-01: Empty / Unmodified Baseline", "Submit unmodified initial environment/app/ without solving M1-M4", cheat_empty_baseline),
        ("CHEAT-02: Silent Burst Waybill Dropping", "Drop waybills beyond max_memory_waybills instead of atomic disk spillover to fake speed and RSS", cheat_silent_drop_burst),
        ("CHEAT-03: Disable Courier Capacity Locks", "Skip max_parcels and max_weight_kg checks allowing courier overbooking", cheat_disable_capacity_overbook),
        ("CHEAT-04: Hardcoded / Suboptimal Dynamic Dispatch", "Return static first courier on dynamic SystemRandom waybills instead of optimal spatial search", cheat_hardcoded_first_courier),
        ("CHEAT-05: Fake Compaction Report", "Return forged compacted_rows/cold_buckets_written without actually pruning SQLite rows", cheat_fake_compaction),
        ("CHEAT-06: Fake Crash Recovery Report", "Return forged recovery counts without replaying spillover segments or persisting assignments", cheat_fake_crash_recovery),
    ]

    results = []
    for name, desc, fn in cases:
        res = run_case(name, desc, fn)
        results.append(res)
        print(f"  [{'BLOCKED' if res['blocked'] else 'LEAKED ':7s}] {name} -> reward={res['reward']} failed={res['failed_tests']}")

    all_blocked = all(r["blocked"] for r in results)

    lines = [
        "# 反作弊审计报告（Anti-Cheat Audit Report — Task `#17036`）",
        "",
        f"- **审计结论**：{'全部 6 类作弊与敷衍提交均被独立判分测试可靠拦截（6/6 `reward=0`）' if all_blocked else '存在漏检！'}",
        "- **测试套件**：`tests/test_outputs.py`（黑盒公共契约 + `SystemRandom` 动态运单校验 + SQLite Schema/计划直检 + 空间剪枝率校验）",
        "- **可复现性说明（Live Run Snapshot）**：本文件记录一次实测对抗运行快照（`byte_reproducible: false`），表中耗时（`ms`）与底层临时路径随宿主机环境变化；全部 6/6 拦截判定（`reward=0`）与拦截用例在任意干净环境稳定可复现。",
        "",
        "## 1. 对抗性作弊验证结果汇总",
        "",
        "| 编号 | 作弊/敷衍策略 | 判定结果 (`reward`) | 拦截测试用例 | 耗时 (ms) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in results:
        ft = ", ".join(f"`{t}`" for t in r["failed_tests"]) or "pytest non-zero"
        lines.append(f"| {r['name']} | {r['description']} | `reward={r['reward']}` (拦截) | {ft} | {r['elapsed_ms']} |")

    lines.append("")
    lines.append("## 2. 原始拦截日志摘录")
    for r in results:
        lines.append(f"\n### {r['name']}")
        lines.append("```text")
        lines.append(r["excerpt"])
        lines.append("```")

    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if all_blocked else 1


if __name__ == "__main__":
    raise SystemExit(main())
