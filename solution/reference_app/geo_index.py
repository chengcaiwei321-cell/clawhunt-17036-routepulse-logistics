"""M2: Exact 2D Spatial Grid Index with expanding Chebyshev ring search & Euclidean lower-bound pruning.

Guarantees mathematically identical minimum-cost feasible assignment (< 1e-6) to O(C) brute-force scan
because cost_score = pickup_km + load_ratio * 2.5 >= pickup_km >= min_distance_to_cell.
"""

import math
from .capacity_pool import CapacityPool
from .models import (
    KM_PER_DEG_LAT,
    KM_PER_DEG_LON,
    Courier,
    Waybill,
    compute_cost_score,
    compute_eta_ms,
    distance_km,
)


class SpatialCourierIndex:
    def __init__(self, couriers: list[Courier], cell_size_km: float = 1.0):
        self.cell_size_km = max(0.1, float(cell_size_km))
        self._hub_cells: dict[str, dict[tuple[int, int], list[Courier]]] = {}
        self._hub_bounds: dict[str, tuple[int, int, int, int]] = {}
        self.candidates_checked = 0
        self.queries_served = 0

        for c in couriers:
            gx, gy = self._coords_to_cell(c.lat, c.lon)
            cells = self._hub_cells.setdefault(c.hub_id, {})
            cells.setdefault((gx, gy), []).append(c)
            b = self._hub_bounds.get(c.hub_id)
            if b is None:
                self._hub_bounds[c.hub_id] = (gx, gx, gy, gy)
            else:
                self._hub_bounds[c.hub_id] = (
                    min(b[0], gx),
                    max(b[1], gx),
                    min(b[2], gy),
                    max(b[3], gy),
                )

    def _coords_to_km(self, lat: float, lon: float) -> tuple[float, float]:
        return lon * KM_PER_DEG_LON, lat * KM_PER_DEG_LAT

    def _coords_to_cell(self, lat: float, lon: float) -> tuple[int, int]:
        x_km, y_km = self._coords_to_km(lat, lon)
        return math.floor(x_km / self.cell_size_km), math.floor(y_km / self.cell_size_km)

    def _cell_min_dist_km(self, qx: float, qy: float, cgx: int, cgy: int) -> float:
        s = self.cell_size_km
        min_x = cgx * s
        max_x = (cgx + 1) * s
        min_y = cgy * s
        max_y = (cgy + 1) * s
        dx = 0.0 if min_x <= qx <= max_x else (min_x - qx if qx < min_x else qx - max_x)
        dy = 0.0 if min_y <= qy <= max_y else (min_y - qy if qy < min_y else qy - max_y)
        return math.hypot(dx, dy)

    def find_best_courier(
        self,
        waybill: Waybill,
        pool: CapacityPool,
    ) -> tuple[Courier, float, int, float] | None:
        """Find exact minimum-cost feasible courier using ring expansion + lower-bound pruning."""
        self.queries_served += 1
        cells = self._hub_cells.get(waybill.hub_id)
        if not cells:
            return None

        qx, qy = self._coords_to_km(waybill.pickup_lat, waybill.pickup_lon)
        qgx = math.floor(qx / self.cell_size_km)
        qgy = math.floor(qy / self.cell_size_km)
        min_gx, max_gx, min_gy, max_gy = self._hub_bounds[waybill.hub_id]
        max_ring = max(abs(qgx - min_gx), abs(max_gx - qgx), abs(qgy - min_gy), abs(max_gy - qgy))

        best: tuple[float, str, Courier, float, int] | None = None
        s = self.cell_size_km

        for ring in range(0, max_ring + 1):
            # Exact Euclidean ring lower bound: any cell at Chebyshev ring r has dist >= (r - 1) * s
            if best is not None and ring >= 2 and (ring - 1) * s > best[0] + 1e-9:
                break

            if ring == 0:
                ring_coords = [(qgx, qgy)]
            else:
                ring_coords = []
                x_lo, x_hi = qgx - ring, qgx + ring
                y_lo, y_hi = qgy - ring, qgy + ring
                for gx in range(x_lo, x_hi + 1):
                    ring_coords.append((gx, y_lo))
                    ring_coords.append((gx, y_hi))
                for gy in range(y_lo + 1, y_hi):
                    ring_coords.append((x_lo, gy))
                    ring_coords.append((x_hi, gy))

            for cgx, cgy in ring_coords:
                bucket = cells.get((cgx, cgy))
                if not bucket:
                    continue
                if best is not None and self._cell_min_dist_km(qx, qy, cgx, cgy) > best[0] + 1e-9:
                    continue
                for c in bucket:
                    self.candidates_checked += 1
                    if not pool.can_accept(c.courier_id, waybill.weight_kg):
                        continue
                    pk = distance_km(c.lat, c.lon, waybill.pickup_lat, waybill.pickup_lon)
                    if best is not None and pk > best[0] + 1e-9:
                        continue
                    eta = compute_eta_ms(c, waybill, pickup_km=pk)
                    if eta > waybill.deadline_ts_ms:
                        continue
                    cost = compute_cost_score(c, pk)
                    if best is None or (cost, c.courier_id) < (best[0], best[1]):
                        best = (cost, c.courier_id, c, pk, eta)

        if best is None:
            return None
        return best[2], best[3], best[4], best[0]

    def avg_candidates_per_query(self) -> float:
        return self.candidates_checked / max(1, self.queries_served)
