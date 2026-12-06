"""Apply night safety gates, then rank physically reachable stop options."""
from dataclasses import dataclass
from datetime import timedelta

from domain import contracts, online, stops
from runtime.errors import BusinessError

WATER_BONUS = 8.0
STAFF_BONUS = 5.0


@dataclass(frozen=True)
class Rider:
    min_light: float
    max_slope: float
    require_water: bool

    @classmethod
    def from_body(cls, data):
        light = stops.numeric(data.get("min_lux", 12), "min_lux")
        slope = stops.numeric(data.get("max_gradient_pct", 8), "max_gradient_pct")
        water = stops.boolean(data.get("require_water", False), "require_water")
        if not 5 <= light <= 300 or not 1 <= slope <= 12:
            raise BusinessError("Night safety bounds are 5–300 lux and 1–12% slope", 400, code="unsafe_preferences")
        return cls(light, slope, water)


def stop_card(row):
    return {
        "stop": row["code"],
        "title": row["title"],
        "chainage_m": row["chainage_m"],
        "detour_m": row["route_offset_m"],
        "condition_revision": row["condition_revision"],
    }


def warning(item, reason, evidence):
    return {**item, "reason": reason, "evidence": evidence}


def score(station, ahead, conservative_light, conservative_slope):
    light_gain = min(70, conservative_light) * 0.35
    climb = conservative_slope * 1.8
    approach = ahead / 600 + station["route_offset_m"] / 35
    amenities = WATER_BONUS * station["water"] + STAFF_BONUS * station["staff_dusk"]
    return round(light_gain + amenities - climb - approach, 3)


def evaluate(prefs, station, payload, ahead):
    item = {**stop_card(station), "ahead_m": ahead, "feature_quality": payload["quality"],
            "served_version": payload["served_version"], "cache": payload["cache"]}
    evidence = payload["evidence"]
    if payload["access"] == "closed":
        return "excluded", warning(item, "patrol_closed", {})
    if prefs.require_water and not station["water"]:
        return "excluded", warning(item, "water_unavailable", evidence)
    if payload["quality"] != "measured":
        if station["staff_dusk"]:
            return "crew_check", {**item, "reasons": payload["flags"], "evidence": evidence,
                                  "instruction": "Ask the trail steward before entering the stop"}
        return "excluded", {**item, "reason": "evidence_required", "flags": payload["flags"], "evidence": evidence}
    light, slope = evidence["light"], evidence["slope"]
    conservative_light = max(0, light["value"] - light["error_bound"])
    conservative_slope = slope["value"] + slope["error_bound"]
    if conservative_light < prefs.min_light:
        return "excluded", warning(item, "underlit", evidence)
    if conservative_slope > prefs.max_slope:
        return "excluded", warning(item, "slope_too_steep", evidence)
    return "stops", {
        **item, "features": payload["features"], "evidence": evidence,
        "conservative_lux": round(conservative_light, 4),
        "conservative_slope_pct": round(conservative_slope, 4),
        "score": score(station, ahead, conservative_light, conservative_slope),
    }


def route_advice(conn, data, role):
    return run(conn, data)


def arrival_advice(conn, data, role):
    speed = stops.numeric(data.get("pace_kmh"), "pace_kmh")
    if not 6 <= speed <= 45:
        raise BusinessError("Projected cycling pace must be 6–45 km/h", 400, code="invalid_pace")
    return run(conn, data, pace_mps=speed / 3.6)


def arrive(prefs, station, payload, ahead, departure, pace_mps):
    """A departure-time observation must still be valid at projected arrival."""
    eta = stops.iso(departure + timedelta(seconds=(ahead + station["route_offset_m"]) / pace_mps))
    category, item = evaluate(prefs, station, payload, ahead)
    item["arrival_at"] = eta
    if category != "stops":
        return category, item
    expiring = [metric for metric, sample in payload["evidence"].items()
                if sample["valid_until"] and sample["valid_until"] <= eta]
    if not expiring:
        return category, item
    flags = [f"{metric}_expires_before_arrival" for metric in expiring]
    downgraded = {**payload, "quality": "degraded", "features": {}, "flags": flags}
    category, item = evaluate(prefs, station, downgraded, ahead)
    return category, {**item, "arrival_at": eta}


def run(conn, data, *, pace_mps=None):
    route = stops.Route.from_body(data)
    prefs = Rider.from_body(data)
    limit = stops.integer(data.get("limit", 5), "limit", 1, 30)
    requested = online.version(data)
    schema = contracts.negotiate(conn, requested)
    as_of = stops.clock(data)
    buckets = {"stops": [], "crew_check": [], "excluded": []}
    for station, ahead in route.candidates(conn):
        ready = online.load(conn, station, schema, as_of)
        if pace_mps is None:
            category, item = evaluate(prefs, station, ready, ahead)
        else:
            category, item = arrive(prefs, station, ready, ahead, as_of, pace_mps)
        buckets[category].append(item)
    buckets["stops"].sort(key=lambda stop: (-stop["score"], stop["ahead_m"], stop["stop"]))
    continuity = keep_current_choice(buckets, data.get("current_stop"))
    return {
        "corridor": route.corridor,
        "requested_version": requested,
        "served_version": schema["version"] if schema else None,
        "as_of": stops.iso(as_of),
        "continuity": continuity,
        "status": "recommended" if buckets["stops"] else "verify_locally" if buckets["crew_check"] else "unavailable",
        **{name: sequence[:limit] for name, sequence in buckets.items()},
        "matched": {name: len(sequence) for name, sequence in buckets.items()},
    }


def compare(conn, data, role):
    """Compare access and physical evidence under two client schema generations."""
    route = stops.Route.from_body(data)
    baseline = online.version(data)
    alternative = data.get("alternative")
    first_schema, second_schema = (contracts.negotiate(conn, version) for version in (baseline, alternative))
    at = stops.clock(data)
    results = []
    for station, ahead in route.candidates(conn):
        first = online.load(conn, station, first_schema, at)
        second = online.load(conn, station, second_schema, at)
        results.append({
            "stop": station["code"], "ahead_m": ahead, "access": first["access"],
            "client_fields": sorted(first["features"]), "alternative_fields": sorted(second["features"]),
            "compatible": first["quality"] == second["quality"] and first["evidence"] == second["evidence"],
            "client_quality": first["quality"], "alternative_quality": second["quality"],
        })
    return {"as_of": stops.iso(at), "comparison": results}



def keep_current_choice(buckets, choice):
    """Avoid changing announced directions for minor score fluctuations."""
    waiting = buckets["stops"]
    if choice is None:
        return "no_prior_choice"
    reference = stops.ref(choice, "current_stop")
    for position, candidate in enumerate(waiting):
        if reference != candidate["stop"]:
            continue
        if position == 0:
            return "still_preferred"
        if waiting[0]["score"] - candidate["score"] > 2.5:
            return "materially_better_option"
        waiting.insert(0, waiting.pop(position))
        return "kept_for_stability"
    return "prior_choice_unavailable"
