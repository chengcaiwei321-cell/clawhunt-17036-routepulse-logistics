"""Initial bottlenecked wave dispatch engine (Pre-M1..M4 baseline).

Intentional baseline bottlenecks:
- Caches every dispatched waybill forever in an unbounded list (`_waybill_history`).
- Ignores `max_memory_waybills` and never spills overflow waves to disk.
- Performs O(C) brute-force courier scan + individual DELETE-mode SQLite commit per waybill.
- `compact()` and `recover_from_crash()` are unimplemented no-ops.
"""

import time
from collections.abc import Iterable
from pathlib import Path
from .capacity_pool import CapacityPool
from .geo_index import SpatialCourierIndex
from .models import Assignment, Courier, HubColdSummary, Waybill
from .storage import LogisticsStorage


class DispatchEngine:
    def __init__(
        self,
        db_path: str | Path,
        couriers: list[Courier],
        max_memory_waybills: int = 2048,
        spillover_dir: str | Path | None = None,
        wave_size: int = 200,
    ):
        self.db_path = Path(db_path)
        self.max_memory_waybills = max_memory_waybills
        self.spillover_dir = Path(spillover_dir) if spillover_dir else self.db_path.parent / "spillover"
        self.wave_size = wave_size

        self.storage = LogisticsStorage(self.db_path)
        self.storage.seed_couriers(couriers)
        hydrated = self.storage.load_couriers()
        self.pool = CapacityPool(hydrated)
        self.geo_index = SpatialCourierIndex(hydrated)

        # Bottleneck: unbounded RAM retention
        self._waybill_history: list[dict] = []
        self._queue_high_watermark = 0
        self._spillover_flushes = 0

    def dispatch_wave(self, waybills: Iterable[Waybill]) -> dict:
        t0 = time.perf_counter()
        batch = list(waybills)
        self._queue_high_watermark = max(self._queue_high_watermark, len(batch))
        dispatched = 0
        unassigned = 0
        duplicates = 0

        for wb in batch:
            if self.storage.waybill_exists(wb.waybill_id):
                duplicates += 1
                continue
            self._waybill_history.append(wb.to_dict())
            self._queue_high_watermark = max(self._queue_high_watermark, len(self._waybill_history))

            match = self.geo_index.find_best_courier(wb, self.pool)
            if match is None:
                self.storage.insert_single_dispatch(wb, None, None)
                unassigned += 1
            else:
                courier, pk, eta, cost = match
                self.pool.reserve(courier.courier_id, wb.weight_kg)
                asgn = Assignment(
                    assignment_id=f"asgn:{wb.waybill_id}",
                    waybill_id=wb.waybill_id,
                    courier_id=courier.courier_id,
                    hub_id=wb.hub_id,
                    distance_km=round(pk, 6),
                    estimated_delivery_ts_ms=eta,
                    cost_score=cost,
                    weight_kg=wb.weight_kg,
                    status="ASSIGNED",
                    assigned_ts_ms=wb.created_ts_ms,
                )
                self.storage.insert_single_dispatch(wb, asgn, courier)
                dispatched += 1

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "dispatched": dispatched,
            "unassigned": unassigned,
            "duplicates_skipped": duplicates,
            "spilled_to_disk": 0,
            "wave_latency_ms": round(elapsed_ms, 3),
        }

    def complete_assignments(self, waybill_ids: list[str]) -> int:
        completed = self.storage.mark_completed(waybill_ids)
        for _, cid, weight in completed:
            c = self.pool.release(cid, weight)
            self.storage.update_courier_capacity(c)
        return len(completed)

    def query_assignments(
        self,
        hub_id: str | None = None,
        status: str | None = None,
        limit: int = 5000,
    ) -> list[Assignment]:
        return self.storage.query_assignments(hub_id=hub_id, status=status, limit=limit)

    def query_hub_summary(self, hub_id: str, start_ts_ms: int, end_ts_ms: int) -> HubColdSummary | None:
        return self.storage.query_hub_summary(hub_id, start_ts_ms, end_ts_ms)

    def compact(self, cutoff_ts_ms: int) -> dict:
        # Unimplemented in baseline
        return {"compacted_rows": 0, "cold_buckets_written": 0}

    def recover_from_crash(self) -> dict:
        # Unimplemented in baseline
        return {"recovered_segments": 0, "recovered_waybills": 0, "duplicates_skipped": 0}

    def get_metrics(self) -> dict:
        base = self.storage.get_counts()
        base["queue_high_watermark"] = self._queue_high_watermark
        base["spillover_flushes"] = self._spillover_flushes
        base["avg_candidates_checked"] = round(self.geo_index.avg_candidates_per_query(), 2)
        return base

    def close(self) -> None:
        self.storage.close()
