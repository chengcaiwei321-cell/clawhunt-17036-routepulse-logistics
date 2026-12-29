"""CLI benchmark runner for RoutePulse-Logistics."""

import argparse
import json
import math
import time
import psutil
from .dispatch import DispatchEngine
from .replay_gen import generate_fleet, generate_wave_workload


def cmd_benchmark(args: argparse.Namespace) -> None:
    fleet = generate_fleet(num_hubs=args.hubs, couriers_per_hub=args.couriers_per_hub, seed=args.seed)
    workload = generate_wave_workload(fleet, num_waybills=args.waybills, seed=args.seed)
    engine = DispatchEngine(
        db_path=args.db,
        couriers=fleet,
        max_memory_waybills=args.max_mem,
        wave_size=args.wave_size,
    )
    proc = psutil.Process()
    rss_start = proc.memory_info().rss / (1024 * 1024)
    latencies = []
    t0 = time.perf_counter()
    for i in range(0, len(workload), args.wave_size):
        res = engine.dispatch_wave(workload[i : i + args.wave_size])
        latencies.append(res["wave_latency_ms"])
    elapsed = time.perf_counter() - t0
    rss_end = proc.memory_info().rss / (1024 * 1024)

    latencies.sort()
    p95 = latencies[max(0, math.ceil(0.95 * len(latencies)) - 1)] if latencies else 0.0
    metrics = engine.get_metrics()
    engine.close()

    print(json.dumps({
        "waybills_submitted": len(workload),
        "elapsed_sec": round(elapsed, 4),
        "throughput_wps": round(len(workload) / max(elapsed, 1e-6), 2),
        "p95_wave_ms": round(p95, 3),
        "rss_start_mb": round(rss_start, 2),
        "rss_end_mb": round(rss_end, 2),
        "metrics": metrics,
    }, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    bm = sub.add_parser("benchmark")
    bm.add_argument("--db", required=True)
    bm.add_argument("--hubs", type=int, default=6)
    bm.add_argument("--couriers-per-hub", type=int, default=200)
    bm.add_argument("--waybills", type=int, default=12000)
    bm.add_argument("--wave-size", type=int, default=200)
    bm.add_argument("--max-mem", type=int, default=2048)
    bm.add_argument("--seed", type=int, default=202608023)
    bm.set_defaults(func=cmd_benchmark)

    args = parser.parse_args()
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
