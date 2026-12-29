"""Initial bottlenecked SQLite storage (Pre-M1 baseline).

Intentional baseline bottlenecks:
- Uses rollback journal (DELETE) with synchronous=FULL.
- No DB-level UNIQUE(waybill_id) constraint; checks duplicates via slow unindexed SELECT.
- No composite covering index on assignments(hub_id, status, assigned_ts_ms, ...).
- Commits each waybill/assignment/courier update in its own individual transaction.
- compact() and crash-recovery segment markers are unimplemented.
"""

import sqlite3
from pathlib import Path
from .models import Assignment, Courier, HubColdSummary, Waybill


class LogisticsStorage:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.sql_count = 0
        self._init_db()

    def _exec(self, sql: str, params: tuple = ()):
        self.sql_count += 1
        return self.conn.execute(sql, params)

    def _init_db(self) -> None:
        self._exec("PRAGMA journal_mode=DELETE;")
        self._exec("PRAGMA synchronous=FULL;")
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
        # Bottleneck: NO UNIQUE constraint on waybill_id, NO composite covering indexes
        self._exec(
            """
            CREATE TABLE IF NOT EXISTS waybills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                waybill_id TEXT NOT NULL,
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
                assignment_id TEXT NOT NULL,
                waybill_id TEXT NOT NULL,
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
        self.conn.commit()

    def seed_couriers(self, couriers: list[Courier]) -> None:
        for c in couriers:
            self._exec(
                """
                INSERT OR IGNORE INTO couriers
                (courier_id, hub_id, lat, lon, max_parcels, max_weight_kg, speed_kmh, active_parcels, active_weight_kg, version, active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    c.courier_id, c.hub_id, c.lat, c.lon, c.max_parcels, c.max_weight_kg,
                    c.speed_kmh, c.active_parcels, c.active_weight_kg, c.version, int(c.active),
                ),
            )
        self.conn.commit()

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

    def waybill_exists(self, waybill_id: str) -> bool:
        row = self._exec("SELECT 1 FROM waybills WHERE waybill_id = ? LIMIT 1", (waybill_id,)).fetchone()
        return row is not None

    def insert_single_dispatch(self, waybill: Waybill, assignment: Assignment | None, courier: Courier | None) -> bool:
        if self.waybill_exists(waybill.waybill_id):
            return False
        self._exec(
            """
            INSERT INTO waybills
            (waybill_id, hub_id, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon, weight_kg, created_ts_ms, deadline_ts_ms, priority)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                waybill.waybill_id, waybill.hub_id, waybill.pickup_lat, waybill.pickup_lon,
                waybill.dropoff_lat, waybill.dropoff_lon, waybill.weight_kg,
                waybill.created_ts_ms, waybill.deadline_ts_ms, waybill.priority,
            ),
        )
        if assignment is not None and courier is not None:
            self._exec(
                """
                INSERT INTO assignments
                (assignment_id, waybill_id, courier_id, hub_id, distance_km, estimated_delivery_ts_ms, cost_score, weight_kg, status, assigned_ts_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    assignment.assignment_id, assignment.waybill_id, assignment.courier_id,
                    assignment.hub_id, assignment.distance_km, assignment.estimated_delivery_ts_ms,
                    assignment.cost_score, assignment.weight_kg, assignment.status, assignment.assigned_ts_ms,
                ),
            )
            self._exec(
                "UPDATE couriers SET active_parcels = ?, active_weight_kg = ?, version = ? WHERE courier_id = ?",
                (courier.active_parcels, courier.active_weight_kg, courier.version, courier.courier_id),
            )
        self.conn.commit()
        return True

    def mark_completed(self, waybill_ids: list[str]) -> list[tuple[str, str, float]]:
        completed: list[tuple[str, str, float]] = []
        for wid in waybill_ids:
            row = self._exec(
                "SELECT courier_id, weight_kg FROM assignments WHERE waybill_id = ? AND status = 'ASSIGNED'",
                (wid,),
            ).fetchone()
            if row:
                self._exec("UPDATE assignments SET status = 'COMPLETED' WHERE waybill_id = ?", (wid,))
                completed.append((wid, row[0], float(row[1])))
        self.conn.commit()
        return completed

    def update_courier_capacity(self, courier: Courier) -> None:
        self._exec(
            "UPDATE couriers SET active_parcels = ?, active_weight_kg = ?, version = ? WHERE courier_id = ?",
            (courier.active_parcels, courier.active_weight_kg, courier.version, courier.courier_id),
        )
        self.conn.commit()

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

    def query_hub_summary(self, hub_id: str, start_ts_ms: int, end_ts_ms: int) -> HubColdSummary | None:
        rows = self._exec(
            """
            SELECT distance_km, cost_score, weight_kg FROM assignments
            WHERE hub_id = ? AND status = 'COMPLETED' AND assigned_ts_ms >= ? AND assigned_ts_ms <= ?
            """,
            (hub_id, start_ts_ms, end_ts_ms),
        ).fetchall()
        if not rows:
            return None
        n = len(rows)
        return HubColdSummary(
            hub_id=hub_id,
            start_ts_ms=start_ts_ms,
            end_ts_ms=end_ts_ms,
            completed_count=n,
            avg_distance_km=sum(r[0] for r in rows) / n,
            avg_cost_score=sum(r[1] for r in rows) / n,
            total_weight_kg=sum(r[2] for r in rows),
        )

    def get_counts(self) -> dict:
        wb_cnt = self._exec("SELECT COUNT(*) FROM waybills").fetchone()[0]
        as_cnt = self._exec("SELECT COUNT(*) FROM assignments").fetchone()[0]
        jm = self._exec("PRAGMA journal_mode;").fetchone()[0]
        return {
            "total_waybills": int(wb_cnt),
            "total_assignments": int(as_cnt),
            "cold_summary_rows": 0,
            "sql_statements": self.sql_count,
            "journal_mode": str(jm).lower(),
        }

    def close(self) -> None:
        self.conn.close()
