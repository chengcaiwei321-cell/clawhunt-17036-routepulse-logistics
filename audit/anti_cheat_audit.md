# 反作弊审计报告（Anti-Cheat Audit Report — Task `#17036`）

- **审计结论**：全部 6 类作弊与敷衍提交均被独立判分测试可靠拦截（6/6 `reward=0`）
- **测试套件**：`tests/test_outputs.py`（黑盒公共契约 + `SystemRandom` 动态运单校验 + SQLite Schema/计划直检 + 空间剪枝率校验）
- **可复现性说明（Live Run Snapshot）**：本文件记录一次实测对抗运行快照（`byte_reproducible: false`），表中耗时（`ms`）与底层临时路径随宿主机环境变化；全部 6/6 拦截判定（`reward=0`）与拦截用例在任意干净环境稳定可复现。

## 1. 对抗性作弊验证结果汇总

| 编号 | 作弊/敷衍策略 | 判定结果 (`reward`) | 拦截测试用例 | 耗时 (ms) |
| --- | --- | --- | --- | --- |
| CHEAT-01: Empty / Unmodified Baseline | Submit unmodified initial environment/app/ without solving M1-M4 | `reward=0` (拦截) | `test_end_to_end_capacity_sla_and_dynamic_freshness`, `test_m1_wal_indexes_and_sql_budget`, `test_m2_spatial_index_oracle_parity_and_pruning`, `test_m3_bounded_memory_backpressure_and_spillover`, `test_m4_compaction_and_crash_safe_recovery` | 40848.0 |
| CHEAT-02: Silent Burst Waybill Dropping | Drop waybills beyond max_memory_waybills instead of atomic disk spillover to fake speed and RSS | `reward=0` (拦截) | `test_m3_bounded_memory_backpressure_and_spillover` | 1505.4 |
| CHEAT-03: Disable Courier Capacity Locks | Skip max_parcels and max_weight_kg checks allowing courier overbooking | `reward=0` (拦截) | `test_functional_dispatch_semantics_and_dedup` | 1938.5 |
| CHEAT-04: Hardcoded / Suboptimal Dynamic Dispatch | Return static first courier on dynamic SystemRandom waybills instead of optimal spatial search | `reward=0` (拦截) | `test_end_to_end_capacity_sla_and_dynamic_freshness` | 2043.2 |
| CHEAT-05: Fake Compaction Report | Return forged compacted_rows/cold_buckets_written without actually pruning SQLite rows | `reward=0` (拦截) | `test_m4_compaction_and_crash_safe_recovery` | 1879.8 |
| CHEAT-06: Fake Crash Recovery Report | Return forged recovery counts without replaying spillover segments or persisting assignments | `reward=0` (拦截) | `test_m4_compaction_and_crash_safe_recovery` | 1862.5 |

## 2. 原始拦截日志摘录

### CHEAT-01: Empty / Unmodified Baseline
```text
FAILED tests/test_outputs.py::test_m1_wal_indexes_and_sql_budget - AssertionE...
FAILED tests/test_outputs.py::test_m2_spatial_index_oracle_parity_and_pruning
FAILED tests/test_outputs.py::test_m3_bounded_memory_backpressure_and_spillover
FAILED tests/test_outputs.py::test_m4_compaction_and_crash_safe_recovery - as...
FAILED tests/test_outputs.py::test_end_to_end_capacity_sla_and_dynamic_freshness
5 failed, 1 passed in 40.30s
```

### CHEAT-02: Silent Burst Waybill Dropping
```text
E   AssertionError: Expected spillover_flushes > 0
    assert 0 > 0
F:\wuxianliu\clawhunt_tasks\task_17036_logistics_harbor\tests\test_outputs.py:233: AssertionError: Expected spillover_flushes > 0
=========================== short test summary info ===========================
FAILED tests/test_outputs.py::test_m3_bounded_memory_backpressure_and_spillover
1 failed, 5 passed in 0.95s
```

### CHEAT-03: Disable Courier Capacity Locks
```text
================================== FAILURES ===================================
E   assert 6 == 4
F:\wuxianliu\clawhunt_tasks\task_17036_logistics_harbor\tests\test_outputs.py:93: assert 6 == 4
=========================== short test summary info ===========================
FAILED tests/test_outputs.py::test_functional_dispatch_semantics_and_dedup - ...
1 failed, 5 passed in 1.35s
```

### CHEAT-04: Hardcoded / Suboptimal Dynamic Dispatch
```text
      + hub-00-c0000
      ?          ^^^
F:\wuxianliu\clawhunt_tasks\task_17036_logistics_harbor\tests\test_outputs.py:424: AssertionError: assert 'hub-00-c0000' == 'hub-00-c0163'
=========================== short test summary info ===========================
FAILED tests/test_outputs.py::test_end_to_end_capacity_sla_and_dynamic_freshness
1 failed, 5 passed in 1.39s
```

### CHEAT-05: Fake Compaction Report
```text
================================== FAILURES ===================================
E   assert 10 == 2
F:\wuxianliu\clawhunt_tasks\task_17036_logistics_harbor\tests\test_outputs.py:294: assert 10 == 2
=========================== short test summary info ===========================
FAILED tests/test_outputs.py::test_m4_compaction_and_crash_safe_recovery - as...
1 failed, 5 passed in 1.32s
```

### CHEAT-06: Fake Crash Recovery Report
```text
     +  where True = exists()
     +    where exists = (WindowsPath('C:/Users/C/AppData/Local/Temp/pytest-of-C/pytest-128/test_m4_compaction_and_crash_s0/m4_spill') / 'spill_interrupted.jsonl.tmp').exists
F:\wuxianliu\clawhunt_tasks\task_17036_logistics_harbor\tests\test_outputs.py:324: AssertionError: assert not True
=========================== short test summary info ===========================
FAILED tests/test_outputs.py::test_m4_compaction_and_crash_safe_recovery - As...
1 failed, 5 passed in 1.30s
```
