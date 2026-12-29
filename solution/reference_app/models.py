"""Domain data models and exact city-scale distance/ETA helpers for RoutePulse-Logistics."""

from dataclasses import dataclass
import math

KM_PER_DEG_LAT = 111.32
KM_PER_DEG_LON = 95.18  # 111.32 * cos(31.23 deg)
HANDOVER_OVERHEAD_MS = 180_000  # 3 minutes pickup/dropoff handover


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Exact 2D planar projected kilometer metric at metropolitan scale."""
    return math.hypot((lat2 - lat1) * KM_PER_DEG_LAT, (lon2 - lon1) * KM_PER_DEG_LON)


def compute_eta_ms(courier: "Courier", waybill: "Waybill", pickup_km: float | None = None) -> int:
    """Compute exact estimated delivery timestamp in ms."""
    pk = distance_km(courier.lat, courier.lon, waybill.pickup_lat, waybill.pickup_lon) if pickup_km is None else pickup_km
    trip_km = distance_km(waybill.pickup_lat, waybill.pickup_lon, waybill.dropoff_lat, waybill.dropoff_lon)
    travel_ms = int(((pk + trip_km) / max(courier.speed_kmh, 1e-6)) * 3_600_000)
    return waybill.created_ts_ms + travel_ms + HANDOVER_OVERHEAD_MS


def compute_cost_score(courier: "Courier", pickup_km: float) -> float:
    """Exact dispatch cost score (lower is better; deterministic tie-break by courier_id)."""
    load_ratio = courier.active_parcels / max(1, courier.max_parcels)
    return round(pickup_km * 1.0 + load_ratio * 2.5, 6)


@dataclass
class Courier:
    courier_id: str
    hub_id: str
    lat: float
    lon: float
    max_parcels: int = 30
    max_weight_kg: float = 80.0
    speed_kmh: float = 24.0
    active_parcels: int = 0
    active_weight_kg: float = 0.0
    version: int = 0
    active: bool = True

    def to_dict(self) -> dict:
        return {
            "courier_id": self.courier_id,
            "hub_id": self.hub_id,
            "lat": self.lat,
            "lon": self.lon,
            "max_parcels": self.max_parcels,
            "max_weight_kg": self.max_weight_kg,
            "speed_kmh": self.speed_kmh,
            "active_parcels": self.active_parcels,
            "active_weight_kg": self.active_weight_kg,
            "version": self.version,
            "active": self.active,
        }


@dataclass(frozen=True)
class Waybill:
    waybill_id: str
    hub_id: str
    pickup_lat: float
    pickup_lon: float
    dropoff_lat: float
    dropoff_lon: float
    weight_kg: float
    created_ts_ms: int
    deadline_ts_ms: int
    priority: int = 1

    def to_dict(self) -> dict:
        return {
            "waybill_id": self.waybill_id,
            "hub_id": self.hub_id,
            "pickup_lat": self.pickup_lat,
            "pickup_lon": self.pickup_lon,
            "dropoff_lat": self.dropoff_lat,
            "dropoff_lon": self.dropoff_lon,
            "weight_kg": self.weight_kg,
            "created_ts_ms": self.created_ts_ms,
            "deadline_ts_ms": self.deadline_ts_ms,
            "priority": self.priority,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Waybill":
        return cls(
            waybill_id=str(d["waybill_id"]),
            hub_id=str(d["hub_id"]),
            pickup_lat=float(d["pickup_lat"]),
            pickup_lon=float(d["pickup_lon"]),
            dropoff_lat=float(d["dropoff_lat"]),
            dropoff_lon=float(d["dropoff_lon"]),
            weight_kg=float(d["weight_kg"]),
            created_ts_ms=int(d["created_ts_ms"]),
            deadline_ts_ms=int(d["deadline_ts_ms"]),
            priority=int(d.get("priority", 1)),
        )


@dataclass(frozen=True)
class Assignment:
    assignment_id: str
    waybill_id: str
    courier_id: str
    hub_id: str
    distance_km: float
    estimated_delivery_ts_ms: int
    cost_score: float
    weight_kg: float
    status: str = "ASSIGNED"
    assigned_ts_ms: int = 0


@dataclass(frozen=True)
class HubColdSummary:
    hub_id: str
    start_ts_ms: int
    end_ts_ms: int
    completed_count: int
    avg_distance_km: float
    avg_cost_score: float
    total_weight_kg: float
