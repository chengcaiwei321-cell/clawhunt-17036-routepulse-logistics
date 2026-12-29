"""Deterministic synthetic metropolitan fleet and promotion wave generator."""

import random
from .models import Courier, Waybill

HUB_CENTERS = [
    ("hub-00", 31.20, 121.40),
    ("hub-01", 31.28, 121.45),
    ("hub-02", 31.15, 121.52),
    ("hub-03", 31.32, 121.35),
    ("hub-04", 31.10, 121.32),
    ("hub-05", 31.24, 121.58),
    ("hub-06", 31.36, 121.50),
    ("hub-07", 31.18, 121.25),
]


def generate_fleet(
    num_hubs: int = 6,
    couriers_per_hub: int = 200,
    seed: int = 202608023,
    max_parcels: int = 40,
    max_weight_kg: float = 120.0,
) -> list[Courier]:
    """Generate deterministic spatial courier fleet distributed across ~10km x 10km hub zones."""
    rng = random.Random(seed)
    fleet: list[Courier] = []
    for h_idx in range(num_hubs):
        hub_id, base_lat, base_lon = HUB_CENTERS[h_idx % len(HUB_CENTERS)]
        if h_idx >= len(HUB_CENTERS):
            hub_id = f"hub-{h_idx:02d}"
        for c_idx in range(couriers_per_hub):
            # Spread across ~10km x 10km zone (~0.09 deg lat x 0.105 deg lon)
            lat = round(base_lat + rng.uniform(-0.045, 0.045), 6)
            lon = round(base_lon + rng.uniform(-0.052, 0.052), 6)
            speed = round(rng.uniform(20.0, 28.0), 2)
            fleet.append(
                Courier(
                    courier_id=f"{hub_id}-c{c_idx:04d}",
                    hub_id=hub_id,
                    lat=lat,
                    lon=lon,
                    max_parcels=max_parcels,
                    max_weight_kg=max_weight_kg,
                    speed_kmh=speed,
                )
            )
    return fleet


def generate_wave_workload(
    couriers: list[Courier],
    num_waybills: int = 12_000,
    seed: int = 202608023,
    duplicate_ratio: float = 0.03,
    start_ts_ms: int = 1_766_900_000_000,
) -> list[Waybill]:
    """Generate deterministic burst waybills with realistic pickup/dropoff coordinates and retries."""
    rng = random.Random(seed + 17)
    hub_map: dict[str, tuple[float, float]] = {}
    for c in couriers:
        if c.hub_id not in hub_map:
            hub_map[c.hub_id] = (c.lat, c.lon)
    # Compute centroid per hub
    hub_ids = sorted(hub_map.keys())
    centers: dict[str, tuple[float, float]] = {}
    for hid in hub_ids:
        hs = [c for c in couriers if c.hub_id == hid]
        centers[hid] = (
            sum(c.lat for c in hs) / len(hs),
            sum(c.lon for c in hs) / len(hs),
        )

    out: list[Waybill] = []
    unique_seq = 0
    ts = start_ts_ms
    for i in range(num_waybills):
        if out and rng.random() < duplicate_ratio:
            dup = out[rng.randrange(max(0, len(out) - 40), len(out))]
            out.append(dup)
            continue

        unique_seq += 1
        ts += rng.randint(5, 35)
        hid = hub_ids[unique_seq % len(hub_ids)]
        clat, clon = centers[hid]
        plat = round(clat + rng.uniform(-0.044, 0.044), 6)
        plon = round(clon + rng.uniform(-0.050, 0.050), 6)
        dlat = round(plat + rng.uniform(-0.015, 0.015), 6)
        dlon = round(plon + rng.uniform(-0.018, 0.018), 6)
        weight = round(rng.uniform(0.5, 4.5), 2)
        # Generous 45-75 min SLA window for standard urban parcels
        sla_ms = rng.randint(45, 75) * 60_000
        out.append(
            Waybill(
                waybill_id=f"wb-{unique_seq:07d}",
                hub_id=hid,
                pickup_lat=plat,
                pickup_lon=plon,
                dropoff_lat=dlat,
                dropoff_lon=dlon,
                weight_kg=weight,
                created_ts_ms=ts,
                deadline_ts_ms=ts + sla_ms,
                priority=1 + (unique_seq % 3),
            )
        )
    return out
