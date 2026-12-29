"""Initial bottlenecked courier spatial search (Pre-M2 baseline).

Intentional baseline bottleneck:
- Performs O(C) brute-force linear scan across the entire fleet on every single waybill.
"""

from .capacity_pool import CapacityPool
from .models import Courier, Waybill, compute_cost_score, compute_eta_ms, distance_km


class SpatialCourierIndex:
    def __init__(self, couriers: list[Courier], cell_size_km: float = 1.0):
        self._couriers = list(couriers)
        self.cell_size_km = cell_size_km
        self.candidates_checked = 0
        self.queries_served = 0

    def find_best_courier(
        self,
        waybill: Waybill,
        pool: CapacityPool,
    ) -> tuple[Courier, float, int, float] | None:
        """Linearly scan ALL couriers to find the feasible minimum-cost courier."""
        self.queries_served += 1
        best: tuple[float, str, Courier, float, int] | None = None

        for c in self._couriers:
            self.candidates_checked += 1
            if not c.active or c.hub_id != waybill.hub_id:
                continue
            if not pool.can_accept(c.courier_id, waybill.weight_kg):
                continue
            pk = distance_km(c.lat, c.lon, waybill.pickup_lat, waybill.pickup_lon)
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
