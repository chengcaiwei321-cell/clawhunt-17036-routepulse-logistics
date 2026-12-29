"""M1-M4: Bounded-memory backpressure wave dispatch engine with WAL batching,
exact spatial grid index, atomic disk spillover, hot/cold compaction, and crash recovery.
"""

import json
import os
import time
from collections import deque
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
        self.max_memory_waybills = max(1, int(max_memory_waybills))
        self.spillover_dir = Path(spillover_dir) if spillover_dir else self.db_path.parent / "spillover"
        self.wave_size = max(1, int(wave_size))

        self.storage = LogisticsStorage(self.db_path)
        self.storage.seed_couriers(couriers)
        hydrated = self.storage.load_couriers()
        self.pool = CapacityPool(hydrated)
        self.geo_index = SpatialCourierIndex(hydrated)

        self._queue_high_watermark = 0
        self._spillover_flushes = 0
        self._spill_seq = 0

    def _next_spill_path(self) -> Path:
        self.spillover_dir.mkdir(parents=True, exist_ok=True)
        self._spill_seq += 1
        ts = int(time.time() * 1000)
        return self.spillover_dir / f"spill_{ts}_{self._spill_seq:06d}.jsonl"

    def _write_spill_segment(self, waybills: list[Waybill]) -> Path:
        """Atomically persist overflow waybills (.tmp -> fsync -> replace)."""
        target = self._next_spill_path()
        tmp = target.with_suffix(".jsonl.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for wb in waybills:
                fh.write(json.dumps(wb.to_dict(), separators=(",", ":")) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
        self._spillover_flushes += 1
        return target

    def _read_spill_segment(self, seg_path: Path) -> list[Waybill]:
        items: list[Waybill] = []
        with seg_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                items.append(Waybill.from_dict(json.loads(line)))
        return items

    def _commit_chunk(
        self,
        chunk: list[Waybill],
        segment_name: str | None = None,
    ) -> tuple[int, int, int]:
        """Deduplicate, run M2 exact spatial dispatch, and persist atomically via M1 WAL."""
        if not chunk:
            return 0, 0, 0

        # 1. Intra-chunk deduplication preserving arrival order
        seen_in_chunk: set[str] = set()
        candidates: list[Waybill] = []
        dup_count = 0
        for wb in chunk:
            if wb.waybill_id in seen_in_chunk:
                dup_count += 1
            else:
                seen_in_chunk.add(wb.waybill_id)
                candidates.append(wb)

        # 2. Single indexed DB batch lookup against previously persisted waybills
        existing_ids = self.storage.find_existing_waybills([w.waybill_id for w in candidates])
        new_waybills: list[Waybill] = []
        for wb in candidates:
            if wb.waybill_id in existing_ids:
                dup_count += 1
            else:
                new_waybills.append(wb)

        # 3. Run exact spatial dispatch & reserve capacity for strictly new waybills
        new_assignments: list[Assignment] = []
        unassigned = 0
        for wb in new_waybills:
            match = self.geo_index.find_best_courier(wb, self.pool)
            if match is None:
                unassigned += 1
                continue
            courier, pk, eta, cost = match
            self.pool.reserve(courier.courier_id, wb.weight_kg)
            new_assignments.append(
                Assignment(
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
            )

        dirty_couriers = self.pool.pop_dirty_couriers()

        # 4. Atomic single-transaction WAL commit
        _, inserted_as = self.storage.commit_wave(
            new_waybills=new_waybills,
            new_assignments=new_assignments,
            updated_couriers=dirty_couriers,
            segment_name=segment_name,
            segment_waybill_count=len(chunk),
            processed_at_ms=int(time.time() * 1000),
        )
        return inserted_as, unassigned, dup_count

    def dispatch_wave(self, waybills: Iterable[Waybill]) -> dict:
        t0 = time.perf_counter()
        mem_queue: deque[Waybill] = deque()
        spill_paths: list[Path] = []
        spill_buf: list[Waybill] = []
        spilled_count = 0

        # M3: Strictly enforce max_memory_waybills while streaming incoming wave burst
        for wb in waybills:
            if len(mem_queue) < self.max_memory_waybills and not spill_paths and not spill_buf:
                mem_queue.append(wb)
                if len(mem_queue) > self._queue_high_watermark:
                    self._queue_high_watermark = len(mem_queue)
            else:
                spill_buf.append(wb)
                spilled_count += 1
                if len(spill_buf) >= self.wave_size:
                    spill_paths.append(self._write_spill_segment(spill_buf))
                    spill_buf.clear()

        if spill_buf:
            spill_paths.append(self._write_spill_segment(spill_buf))
            spill_buf.clear()

        total_dispatched = 0
        total_unassigned = 0
        total_dups = 0

        while mem_queue:
            chunk = [mem_queue.popleft() for _ in range(min(self.wave_size, len(mem_queue)))]
            disp, un, dup = self._commit_chunk(chunk)
            total_dispatched += disp
            total_unassigned += un
            total_dups += dup

        for seg_path in spill_paths:
            seg_waybills = self._read_spill_segment(seg_path)
            disp, un, dup = self._commit_chunk(seg_waybills, segment_name=seg_path.name)
            total_dispatched += disp
            total_unassigned += un
            total_dups += dup
            if seg_path.exists():
                seg_path.unlink()

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "dispatched": total_dispatched,
            "unassigned": total_unassigned,
            "duplicates_skipped": total_dups,
            "spilled_to_disk": spilled_count,
            "wave_latency_ms": round(elapsed_ms, 3),
        }

    def complete_assignments(self, waybill_ids: list[str]) -> int:
        def _release_cb(completed_rows: list[tuple[str, str, float]]) -> list[Courier]:
            for _, cid, weight in completed_rows:
                self.pool.release(cid, weight)
            return self.pool.pop_dirty_couriers()

        done = self.storage.mark_completed(waybill_ids, updated_couriers_cb=_release_cb)
        return len(done)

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
        return self.storage.compact(cutoff_ts_ms)

    def recover_from_crash(self) -> dict:
        """M4: Idempotently replay any uncommitted spillover segments left after an abrupt crash."""
        if not self.spillover_dir.exists():
            return {"recovered_segments": 0, "recovered_waybills": 0, "duplicates_skipped": 0}

        for tmp in self.spillover_dir.glob("*.tmp"):
            tmp.unlink(missing_ok=True)

        segments = sorted(self.spillover_dir.glob("spill_*.jsonl"))
        rec_segments = 0
        rec_waybills = 0
        dup_skipped = 0

        for seg in segments:
            if self.storage.is_segment_processed(seg.name):
                seg.unlink(missing_ok=True)
                continue
            waybills = self._read_spill_segment(seg)
            disp, un, dup = self._commit_chunk(waybills, segment_name=seg.name)
            rec_segments += 1
            rec_waybills += disp + un
            dup_skipped += dup
            seg.unlink(missing_ok=True)

        return {
            "recovered_segments": rec_segments,
            "recovered_waybills": rec_waybills,
            "duplicates_skipped": dup_skipped,
        }

    def get_metrics(self) -> dict:
        base = self.storage.get_counts()
        base["queue_high_watermark"] = self._queue_high_watermark
        base["spillover_flushes"] = self._spillover_flushes
        base["avg_candidates_checked"] = round(self.geo_index.avg_candidates_per_query(), 2)
        return base

    def close(self) -> None:
        self.storage.close()
