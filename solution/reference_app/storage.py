"""M1 + M4: High-throughput SQLite WAL storage with covering indexes, batched commits,
hot/cold tiered archive compaction, and crash-safe spillover segment tracking.
"""

import sqlite3
from pathlib import Path
from .models import Assignment, Courier, HubColdSummary, Waybill


class LogisticsStorage:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), isolation_level=None)
        self.sql_count = 0
        self._init_db()

    def _exec(self, sql: str, params: tuple = ()):
        self.sql_count += 1
        return self.conn.execute(sql, params)

    def _execmany(self, sql: str, seq):
        self.sql_count += 1
        return self.conn.executemany(sql, seq)

    def _init_db(self) -> None:
        self._exec("PRAGMA journal_mode=WAL;")
        self._exec("PRAGMA synchronous=NORMAL;")
        self._exec("PRAGMA temp_store=MEMORY;")
        self._exec("PRAGMA cache_size=-16000;")

        self._exec(
            """
            CREATE TABLE IF NOT EXISTS couriers (
                courier_id TEXT PRIMARY KEY,
                hub_id TEXT NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                max_parcels INTEGER NOT NULL,
                max_weight_kg REAL NOT NULL,
                speed_kmh REAL NOT NULL,
                active_parcels INTEGER NOT NULL DEFAULT 0,
                active_weight_kg REAL NOT NULL DEFAULT 0.0,
                version INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        self._exec(
            """
            CREATE TABLE IF NOT EXISTS waybills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                waybill_id TEXT NOT NULL UNIQUE,
                hub_id TEXT NOT NULL,
                pickup_lat REAL NOT NULL,
                pickup_lon REAL NOT NULL,
                dropoff_lat REAL NOT NULL,
                dropoff_lon REAL NOT NULL,
                weight_kg REAL NOT NULL,
                created_ts_ms INTEGER NOT NULL,
                deadline_ts_ms INTEGER NOT NULL,
                priority INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        self._exec(
            """
            CREATE TABLE IF NOT EXISTS assignments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                assignment_id TEXT NOT NULL UNIQUE,
                waybill_id TEXT NOT NULL UNIQUE,
                courier_id TEXT NOT NULL,
                hub_id TEXT NOT NULL,
                distance_km REAL NOT NULL,
                estimated_delivery_ts_ms INTEGER NOT NULL,
                cost_score REAL NOT NULL,
                weight_kg REAL NOT NULL,
                status TEXT NOT NULL,
                assigned_ts_ms INTEGER NOT NULL
            )
            """
        )
        self._exec(
            """
            CREATE INDEX IF NOT EXISTS idx_assign_hub_status_ts_cost
            ON assignments(hub_id, status, assigned_ts_ms, cost_score, distance_km, weight_kg);
            """
        )
        self._exec(
            """
            CREATE TABLE IF NOT EXISTS cold_hub_summaries (
                hub_id TEXT NOT NULL,
                bucket_start_ms INTEGER NOT NULL,
                completed_count INTEGER NOT NULL,
                sum_distance_km REAL NOT NULL,
                sum_cost_score REAL NOT NULL,
                total_weight_kg REAL NOT NULL,
                PRIMARY KEY (hub_id, bucket_start_ms)
            )
            """
        )
        self._exec(
            """
            CREATE TABLE IF NOT EXISTS processed_spills (
                segment_name TEXT PRIMARY KEY,
                waybill_count INTEGER NOT NULL,
                processed_at_ms INTEGER NOT NULL
            )
            """
        )

    def seed_couriers(self, couriers: list[Courier]) -> None:
        if not couriers:
            return
        self._exec("BEGIN IMMEDIATE")
        try:
            self._execmany(
                """
                INSERT OR IGNORE INTO couriers
                (courier_id, hub_id, lat, lon, max_parcels, max_weight_kg, speed_kmh, active_parcels, active_weight_kg, version, active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        c.courier_id, c.hub_id, c.lat, c.lon, c.max_parcels, c.max_weight_kg,
                        c.speed_kmh, c.active_parcels, c.active_weight_kg, c.version, int(c.active),
                    )
                    for c in couriers
                ],
            )
            self._exec("COMMIT")
        except Exception:
            self._exec("ROLLBACK")
            raise

    def load_couriers(self) -> list[Courier]:
        rows = self._exec(
            "SELECT courier_id, hub_id, lat, lon, max_parcels, max_weight_kg, speed_kmh, active_parcels, active_weight_kg, version, active FROM couriers"
        ).fetchall()
        return [
            Courier(
                courier_id=r[0], hub_id=r[1], lat=r[2], lon=r[3], max_parcels=r[4],
                max_weight_kg=r[5], speed_kmh=r[6], active_parcels=r[7],
                active_weight_kg=r[8], version=r[9], active=bool(r[10]),
            )
            for r in rows
        ]

    def find_existing_waybills(self, waybill_ids: list[str]) -> set[str]:
        """Single batched indexed lookup of already-persisted waybill IDs."""
        if not waybill_ids:
            return set()
        found: set[str] = set()
        # Stay well below SQLite 999 variable limit
        for i in range(0, len(waybill_ids), 500):
            chunk = waybill_ids[i : i + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._exec(
                f"SELECT waybill_id FROM waybills WHERE waybill_id IN ({placeholders})",
                tuple(chunk),
            ).fetchall()
            for (wid,) in rows:
                found.add(wid)
        return found

    def is_segment_processed(self, segment_name: str) -> bool:
        row = self._exec(
            "SELECT 1 FROM processed_spills WHERE segment_name = ? LIMIT 1",
            (segment_name,),
        ).fetchone()
        return row is not None

    def commit_wave(
        self,
        new_waybills: list[Waybill],
        new_assignments: list[Assignment],
        updated_couriers: list[Courier],
        segment_name: str | None = None,
        segment_waybill_count: int = 0,
        processed_at_ms: int = 0,
    ) -> tuple[int, int]:
        """Atomically persist waybills, assignments, courier capacity updates, and optional spill marker."""
        self._exec("BEGIN IMMEDIATE")
        try:
            inserted_wb = 0
            inserted_as = 0
            if new_waybills:
                cur = self._execmany(
                    """
                    INSERT OR IGNORE INTO waybills
                    (waybill_id, hub_id, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon, weight_kg, created_ts_ms, deadline_ts_ms, priority)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            w.waybill_id, w.hub_id, w.pickup_lat, w.pickup_lon,
                            w.dropoff_lat, w.dropoff_lon, w.weight_kg,
                            w.created_ts_ms, w.deadline_ts_ms, w.priority,
                        )
                        for w in new_waybills
                    ],
                )
                inserted_wb = cur.rowcount if cur.rowcount >= 0 else len(new_waybills)

            if new_assignments:
                cur_a = self._execmany(
                    """
                    INSERT OR IGNORE INTO assignments
                    (assignment_id, waybill_id, courier_id, hub_id, distance_km, estimated_delivery_ts_ms, cost_score, weight_kg, status, assigned_ts_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            a.assignment_id, a.waybill_id, a.courier_id, a.hub_id,
                            a.distance_km, a.estimated_delivery_ts_ms, a.cost_score,
                            a.weight_kg, a.status, a.assigned_ts_ms,
                        )
                        for a in new_assignments
                    ],
                )
                inserted_as = cur_a.rowcount if cur_a.rowcount >= 0 else len(new_assignments)

            if updated_couriers:
                self._execmany(
                    "UPDATE couriers SET active_parcels = ?, active_weight_kg = ?, version = ? WHERE courier_id = ?",
                    [
                        (c.active_parcels, c.active_weight_kg, c.version, c.courier_id)
                        for c in updated_couriers
                    ],
                )

            if segment_name is not None:
                self._exec(
                    "INSERT OR IGNORE INTO processed_spills (segment_name, waybill_count, processed_at_ms) VALUES (?, ?, ?)",
                    (segment_name, segment_waybill_count, processed_at_ms),
                )

            self._exec("COMMIT")
            return inserted_wb, inserted_as
        except Exception:
            self._exec("ROLLBACK")
            raise

    def mark_completed(self, waybill_ids: list[str], updated_couriers_cb=None) -> list[tuple[str, str, float]]:
        if not waybill_ids:
            return []
        self._exec("BEGIN IMMEDIATE")
        try:
            placeholders = ",".join("?" for _ in waybill_ids)
            rows = self._exec(
                f"SELECT waybill_id, courier_id, weight_kg FROM assignments WHERE waybill_id IN ({placeholders}) AND status = 'ASSIGNED'",
                tuple(waybill_ids),
            ).fetchall()
            completed = [(r[0], r[1], float(r[2])) for r in rows]
            if completed:
                self._execmany(
                    "UPDATE assignments SET status = 'COMPLETED' WHERE waybill_id = ?",
                    [(w,) for w, _, _ in completed],
                )
                if updated_couriers_cb is not None:
                    dirty = updated_couriers_cb(completed)
                    if dirty:
                        self._execmany(
                            "UPDATE couriers SET active_parcels = ?, active_weight_kg = ?, version = ? WHERE courier_id = ?",
                            [(c.active_parcels, c.active_weight_kg, c.version, c.courier_id) for c in dirty],
                        )
            self._exec("COMMIT")
            return completed
        except Exception:
            self._exec("ROLLBACK")
            raise

    def compact(self, cutoff_ts_ms: int) -> dict:
        """M4: Atomically aggregate COMPLETED assignments older than cutoff into 60s cold_hub_summaries and prune raw rows."""
        self._exec("BEGIN IMMEDIATE")
        try:
            rows = self._exec(
                """
                SELECT waybill_id, hub_id, assigned_ts_ms, distance_km, cost_score, weight_kg
                FROM assignments
                WHERE status = 'COMPLETED' AND assigned_ts_ms < ?
                """,
                (cutoff_ts_ms,),
            ).fetchall()
            if not rows:
                self._exec("COMMIT")
                return {"compacted_rows": 0, "cold_buckets_written": 0}

            buckets: dict[tuple[str, int], list[float]] = {}
            waybill_ids_to_delete: list[tuple[str]] = []
            for wid, hub_id, ts_ms, dist, cost, weight in rows:
                waybill_ids_to_delete.append((wid,))
                b_start = (int(ts_ms) // 60_000) * 60_000
                key = (hub_id, b_start)
                acc = buckets.get(key)
                if acc is None:
                    buckets[key] = [1, float(dist), float(cost), float(weight)]
                else:
                    acc[0] += 1
                    acc[1] += float(dist)
                    acc[2] += float(cost)
                    acc[3] += float(weight)

            self._execmany(
                """
                INSERT INTO cold_hub_summaries
                (hub_id, bucket_start_ms, completed_count, sum_distance_km, sum_cost_score, total_weight_kg)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(hub_id, bucket_start_ms) DO UPDATE SET
                    completed_count = completed_count + excluded.completed_count,
                    sum_distance_km = sum_distance_km + excluded.sum_distance_km,
                    sum_cost_score = sum_cost_score + excluded.sum_cost_score,
                    total_weight_kg = total_weight_kg + excluded.total_weight_kg
                """,
                [
                    (hid, b_start, int(acc[0]), acc[1], acc[2], acc[3])
                    for (hid, b_start), acc in sorted(buckets.items())
                ],
            )
            del_cur = self._exec(
                "DELETE FROM assignments WHERE status = 'COMPLETED' AND assigned_ts_ms < ?",
                (cutoff_ts_ms,),
            )
            deleted_rows = del_cur.rowcount if del_cur.rowcount >= 0 else len(rows)
            self._execmany("DELETE FROM waybills WHERE waybill_id = ?", waybill_ids_to_delete)
            self._exec("COMMIT")
            return {"compacted_rows": deleted_rows, "cold_buckets_written": len(buckets)}
        except Exception:
            self._exec("ROLLBACK")
            raise

    def fetch_cold_summary(self, hub_id: str, start_ts_ms: int, end_ts_ms: int) -> tuple[int, float, float, float]:
        b_start = (start_ts_ms // 60_000) * 60_000
        rows = self._exec(
            """
            SELECT completed_count, sum_distance_km, sum_cost_score, total_weight_kg
            FROM cold_hub_summaries
            WHERE hub_id = ? AND bucket_start_ms >= ? AND bucket_start_ms <= ?
            """,
            (hub_id, b_start, end_ts_ms),
        ).fetchall()
        cnt = sum(int(r[0]) for r in rows)
        sd = sum(float(r[1]) for r in rows)
        sc = sum(float(r[2]) for r in rows)
        sw = sum(float(r[3]) for r in rows)
        return cnt, sd, sc, sw

    def query_hub_summary(self, hub_id: str, start_ts_ms: int, end_ts_ms: int) -> HubColdSummary | None:
        hot_rows = self._exec(
            """
            SELECT distance_km, cost_score, weight_kg
            FROM assignments
            WHERE hub_id = ? AND status = 'COMPLETED' AND assigned_ts_ms >= ? AND assigned_ts_ms <= ?
            """,
            (hub_id, start_ts_ms, end_ts_ms),
        ).fetchall()
        h_cnt = len(hot_rows)
        h_sd = sum(float(r[0]) for r in hot_rows)
        h_sc = sum(float(r[1]) for r in hot_rows)
        h_sw = sum(float(r[2]) for r in hot_rows)

        c_cnt, c_sd, c_sc, c_sw = self.fetch_cold_summary(hub_id, start_ts_ms, end_ts_ms)
        tot_cnt = h_cnt + c_cnt
        if tot_cnt == 0:
            return None
        return HubColdSummary(
            hub_id=hub_id,
            start_ts_ms=start_ts_ms,
            end_ts_ms=end_ts_ms,
            completed_count=tot_cnt,
            avg_distance_km=(h_sd + c_sd) / tot_cnt,
            avg_cost_score=(h_sc + c_sc) / tot_cnt,
            total_weight_kg=round(h_sw + c_sw, 6),
        )

    def query_assignments(self, hub_id: str | None = None, status: str | None = None, limit: int = 5000) -> list[Assignment]:
        clauses = []
        params = []
        if hub_id is not None:
            clauses.append("hub_id = ?")
            params.append(hub_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self._exec(
            f"""
            SELECT assignment_id, waybill_id, courier_id, hub_id, distance_km,
                   estimated_delivery_ts_ms, cost_score, weight_kg, status, assigned_ts_ms
            FROM assignments {where} ORDER BY id ASC LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [Assignment(*r) for r in rows]

    def get_counts(self) -> dict:
        wb_cnt = self._exec("SELECT COUNT(*) FROM waybills").fetchone()[0]
        as_cnt = self._exec("SELECT COUNT(*) FROM assignments").fetchone()[0]
        cold_cnt = self._exec("SELECT COUNT(*) FROM cold_hub_summaries").fetchone()[0]
        jm = self._exec("PRAGMA journal_mode;").fetchone()[0]
        return {
            "total_waybills": int(wb_cnt),
            "total_assignments": int(as_cnt),
            "cold_summary_rows": int(cold_cnt),
            "sql_statements": self.sql_count,
            "journal_mode": str(jm).lower(),
        }

    def close(self) -> None:
        self.conn.close()
