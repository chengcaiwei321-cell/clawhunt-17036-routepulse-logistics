"""M2: Live courier capacity & optimistic-version pool with strict overload rejection."""

from .models import Courier


class CapacityPool:
    def __init__(self, couriers: list[Courier]):
        self._couriers: dict[str, Courier] = {c.courier_id: c for c in couriers}
        self._dirty: set[str] = set()

    def get(self, courier_id: str) -> Courier:
        return self._couriers[courier_id]

    def all_couriers(self) -> list[Courier]:
        return list(self._couriers.values())

    def can_accept(self, courier_id: str, weight_kg: float) -> bool:
        c = self._couriers[courier_id]
        if not c.active:
            return False
        if c.active_parcels + 1 > c.max_parcels:
            return False
        if c.active_weight_kg + weight_kg > c.max_weight_kg + 1e-9:
            return False
        return True

    def reserve(self, courier_id: str, weight_kg: float) -> Courier:
        if not self.can_accept(courier_id, weight_kg):
            raise ValueError(f"Capacity exceeded for courier {courier_id}")
        c = self._couriers[courier_id]
        c.active_parcels += 1
        c.active_weight_kg = round(c.active_weight_kg + weight_kg, 6)
        c.version += 1
        self._dirty.add(courier_id)
        return c

    def release(self, courier_id: str, weight_kg: float) -> Courier:
        c = self._couriers[courier_id]
        c.active_parcels = max(0, c.active_parcels - 1)
        c.active_weight_kg = max(0.0, round(c.active_weight_kg - weight_kg, 6))
        c.version += 1
        self._dirty.add(courier_id)
        return c

    def pop_dirty_couriers(self) -> list[Courier]:
        dirty = [self._couriers[cid] for cid in self._dirty]
        self._dirty.clear()
        return dirty
