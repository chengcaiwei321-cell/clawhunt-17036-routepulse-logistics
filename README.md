# RoutePulse-Logistics — ClawHunt `#17036` (`#08023`) Harbor Benchmark Task

> **任务类型**：B4 超长程工程任务环境（Harbor）· 性能与容量工程 · 物流调度 · 困难  
> **核心主题**：1,200 名城配骑手空间网格索引、时间窗批量派单、有界内存背压溢写、热冷分层归档压缩与崩溃幂等重放恢复。

## 目录结构（标准 Harbor 格式 + 完整审计证据）
- `task.toml` & `instruction.md`：标准 Harbor 任务清单与详细工程规格说明。
- `environment/`：`Dockerfile`（固定 `python:3.12-slim`，构建上下文为 `environment/`）、锁定 `requirements.txt` 与初始可运行瓶颈包 `environment/app/`（含 `__init__.py` 共 8 个模块；小流量功能完全正确，容量/空间扫描/内存/压缩/崩溃恢复未达标）。
- `solution/`：Harbor 参考解安装入口 `solve.sh` 与 4 里程碑完整参考实现包 `solution/reference_app/`（同结构 8 个模块，含 `__init__.py`）。
- `tests/`：Harbor 判分入口 `test.sh`、`__init__.py` 与独立黑盒测试套件 `test_outputs.py`。
- `milestones/`：里程碑拆解文档 `MILESTONES.md`、机器可读依赖图 `dag.json` 及 4 个独立检查点 `checkpoints/test_m1.py..test_m4.py`。
- `audit/`：15 组物流域变异测试（`run_mutation_test.py` + `mutation_report.json`）、6 类反作弊对抗审计（`run_anti_cheat_audit.py` + `anti_cheat_audit.md`）、分阶段离线试做脚本与实测快照（`run_model_trial.py` + `model_trial_trace.jsonl`）、性能对比实测快照（`reference_metrics.json`）、原始运行日志（`logs/`）与源码校验清单（`provenance_manifest.json`）。
- `LICENSE_AND_PROVENANCE.md`：100% 原创溯源、开源依赖清单及覆盖 AI 模型训练、评测与改写加工的永久授权书。

---

## 干净环境可复现验证命令（明确区分加载的代码目录与 `__init__.py` 包路径）

### 路径 A：本机 Python 验证（不修改 `environment/app/`）

> **包路径说明**：`environment/app/` 与 `solution/reference_app/` 均包含完整的 8 个 Python 模块（`__init__.py`、`models.py`、`replay_gen.py`、`storage.py`、`geo_index.py`、`capacity_pool.py`、`dispatch.py`、`cli.py`）。设置 `PYTHONPATH=environment` 时，`from app.dispatch import DispatchEngine` 直接解析至 `environment/app/__init__.py`；将 `solution/reference_app/*.py`（含 `__init__.py`）复制到 `ref_ws/app/` 后，设置 `PYTHONPATH=ref_ws` 即直接解析至 `ref_ws/app/__init__.py`。

```bash
# 0. 安装锁定测试依赖（Python 3.12 内置 sqlite3）
pip install -r environment/requirements.txt

# 1. 空提交基线验证 — 加载未修改的 `environment/app/`（含 `__init__.py`）-> FAIL (exit != 0, reward=0)
#    (仅基础派单语义与去重回归通过，M1/M2/M3/M4 与 SLA 均失败)
PYTHONPATH=environment python -m pytest tests/test_outputs.py -v

# 2. 参考解全量判分与 4 个里程碑检查点验证 — 幂等复制 `solution/reference_app/*.py`
#    （含 `__init__.py`）至独立目录 `ref_ws/app/`，不修改 `environment/app/` -> 12/12 PASS (reward=1)
mkdir -p ref_ws/app
cp -f solution/reference_app/*.py ref_ws/app/
PYTHONPATH=ref_ws python -m pytest tests/test_outputs.py milestones/checkpoints/ -v
```

### 路径 B：Docker 容器（Harbor 标准路径 `/app/app`）验证

```bash
# 使用 environment/ 作为构建上下文构建镜像（容器内 /app/app 初始为 environment/app）
docker build -f environment/Dockerfile -t routepulse-17036 environment/

# 空提交基线（容器内 /app/app 未经 solve.sh 修改 -> reward=0）:
docker run --rm -v ./tests:/tests:ro routepulse-17036 bash /tests/test.sh

# 参考解验证（先通过 solution/solve.sh 将 solution/reference_app/*.py 覆盖至容器内 /app/app，再运行 /tests/test.sh -> reward=1）:
# 在 Harbor 运行器中按 task.toml 依次执行 solution/solve.sh 与 tests/test.sh 即可。
```

### 路径 C：审计、变异测试、反作弊与结构校验

```bash
# 3. 校验 39 份静态源码 SHA-256 指纹 + 7 份实测快照的 Schema 与通过结论
python audit/verify_harbor_layout.py

# 4. 执行 15 组物流域变异测试（在隔离临时目录注入 solution/reference_app/ 副本，要求击杀率 >= 90%）
python audit/run_mutation_test.py

# 5. 执行 6 类反作弊对抗审计（在隔离临时目录构造 6 类作弊补丁，要求 6/6 reward=0）
python audit/run_anti_cheat_audit.py

# 6. 重新运行分阶段离线试做与基准脚本（在隔离临时目录分别运行 environment/app 与 solution/reference_app）
python audit/run_model_trial.py

# 7. 重新运行后再次校验仍 100% PASS（静态源码 SHA-256 与动态运行快照解耦）
python audit/verify_harbor_layout.py
```

---

## 可复现性边界说明（确定性验证 vs 实测快照）

1. **确定性、跨机器稳定复现项**：
   - 空提交（`environment/app/`）判分失败（`reward=0`）且基础功能测试通过；参考解（`solution/reference_app/`）6/6 判分通过（`reward=1`）且 4 个里程碑检查点共 12/12 全部通过。
   - 硬件无关指标：单 200 单波次 SQL 语句数 ≤ 10、`EXPLAIN QUERY PLAN` 命中复合覆盖索引、2D 空间网格选单与暴力真值误差 `< 1e-6` 且平均候选扫描率 `< 35%`、零丢单/零骑手超载、15/15 变异体击杀（100%）、6/6 反作弊拦截（`reward=0`）、39 份静态源码的 `static_bundle_sha256`。
2. **宿主机相关的实测运行快照（`byte_reproducible: false`，非逐字节复现）**：
   - `audit/model_trial_trace.jsonl`、`audit/reference_metrics.json`、`audit/mutation_report.json`、`audit/anti_cheat_audit.md` 及 `audit/logs/*.log` 均为离线分阶段试做/审计脚本在交付宿主机上的一次**真实运行快照**。
   - 其中 UTC 时间戳（`timestamp_iso`）、墙钟耗时（`wait_ms` / `elapsed_ms`）、绝对吞吐（`waybills/s`）、P95 延迟与 RSS 内存随宿主机硬件环境变化，**不声明为逐字节可复现**；但所有 SLA 门槛（`>= 3,000 wps`、`>= 8x` 提速、`< 25ms` P95、`< 128 MB` RSS）及通过结论均可稳定复现。
   - `audit/model_trial_trace.jsonl` 每条记录均显式标注 `trial_kind: "live_staged_harness_snapshot"`、`byte_reproducible: false`、`code_loaded` 与 `estimate_method: "chars_div_4"`（透明声明 `input_tokens`/`output_tokens` 为离线脚本按字符数除以 4 估算的上下文与代码规模指标，非云端计费日志）。
