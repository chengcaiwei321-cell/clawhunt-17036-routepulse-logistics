# 里程碑拆解与依赖图（Milestones & DAG — Task `#17036`）

本题（**RoutePulse-Logistics**）的工程复杂度源自 4 个强耦合的性能与容量改造阶段，任一前置里程碑未达标都会直接导致后续阶段在吞吐、最优性或崩溃一致性上失败。

```mermaid
flowchart LR
    M1["M1: SQLite WAL 批写、UNIQUE 约束与复合覆盖索引<br/>(storage.py | 0-10h)"] --> M2["M2: 2D 空间网格索引与运力池零超载<br/>(geo_index.py + capacity_pool.py | 10-20h)"]
    M2 --> M3["M3: 有界内存背压与原子磁盘溢写回放<br/>(dispatch.py | 20-30h)"]
    M1 --> M4["M4: 60s 热冷归档压缩与崩溃幂等重放<br/>(storage.py + dispatch.py | 30-40h)"]
    M3 --> M4
```

## 阶段详述与检查点映射

| 里程碑 | 预计工时 | 前置依赖 | 核心改造模块 | 独立检查点 | 验收门槛 |
| --- | --- | --- | --- | --- | --- |
| **M1** | 10h | 无 | `storage.py` | `milestones/checkpoints/test_m1.py` | WAL 模式、`UNIQUE(waybill_id)`、复合覆盖索引、单 200 单波次 SQL ≤ 10 |
| **M2** | 10h | M1 | `geo_index.py`, `capacity_pool.py` | `milestones/checkpoints/test_m2.py` | 空间网格切比雪夫环扩展与暴力真值误差 `< 1e-6`、扫描候选率 `< 35%`、零超载 |
| **M3** | 10h | M2 | `dispatch.py` | `milestones/checkpoints/test_m3.py` | 严守 `max_memory_waybills`、`.tmp + fsync + replace` 原子溢写、零丢单且与非溢写派单 100% 一致 |
| **M4** | 10h | M1 + M3 | `storage.py`, `dispatch.py` | `milestones/checkpoints/test_m4.py` | 60s `cold_hub_summaries` 归档删热行、透明热冷合并查询、模拟崩溃多次重放幂等、端到端 SLA 达标 |
