"""Plan where to refill a water bottle along a corridor.

The rider starts with a full bottle (or, when re-planning mid-ride, with the
remaining range reported at the current position). A bottle covers at most
``bottle_range_m`` metres of actual travel. Every leg counts the main-path
chainage difference plus the in-and-out branch of the stops it connects, and
the last bottle must reach the destination without another refill.

A water point may only be used when it is still qualified at the projected
arrival: closure, missing/degraded evidence, under-lighting, an excessive
slope or an about-to-expire reading all disqualify it. The same gating as
``ride-advice`` / ``arrival-advice`` is reused so a late patrol record that
withdraws a water point simply removes it on the next request.

Two costs matter: the total branch detour and the longest single-bottle leg.
The dynamic program keeps every non-dominated (Pareto) state; a plan that
improves one cost without raising the other always wins.
"""
from dataclasses import dataclass

from domain import advice, contracts, online, stops
from runtime.errors import BusinessError

MAX_RANGE_M = 100_000
MAX_DESTINATION_AHEAD_M = 100_000


@dataclass(frozen=True)
class Plan:
    fills: tuple
    total_detour_m: int
    max_leg_m: int
    remaining_at_destination_m: int

    def as_dict(self, water_points):
        detail = {point["code"]: point for point in water_points}
        return {
            "fills": [
                {
                    "stop": code,
                    "title": detail[code]["title"],
                    "chainage_m": detail[code]["chainage_m"],
                    "ahead_m": detail[code]["ahead_m"],
                    "detour_m": detail[code]["route_offset_m"] * 2,
                }
                for code in self.fills
            ],
            "total_detour_m": self.total_detour_m,
            "max_leg_m": self.max_leg_m,
            "remaining_at_destination_m": self.remaining_at_destination_m,
        }


def water_advice(conn, data, role):
    speed = stops.numeric(data["pace_kmh"], "pace_kmh") if "pace_kmh" in data else None
    if speed is not None and not 6 <= speed <= 45:
        raise BusinessError("Projected cycling pace must be 6–45 km/h", 400, code="invalid_pace")
    pace_mps = speed / 3.6 if speed is not None else None

    bottle_range = stops.integer(data.get("bottle_range_m"), "bottle_range_m", 1, MAX_RANGE_M)
    remaining = stops.integer(
        data.get("remaining_m", bottle_range), "remaining_m", 0, bottle_range,
    )
    direction = data.get("direction")
    if direction not in stops.DIRECTION:
        raise BusinessError("Choose outbound or inbound cycle direction", 400, code="invalid_direction")
    corridor = stops.ref(data.get("corridor"), "corridor")
    at_m = stops.integer(data.get("at_m"), "at_m", 0, 1_000_000)
    destination = stops.integer(data.get("destination_m"), "destination_m", 0, 1_000_000)
    sign = 1 if direction == "outbound" else -1
    ahead_total = (destination - at_m) * sign
    if not 1 <= ahead_total <= MAX_DESTINATION_AHEAD_M:
        raise BusinessError("Destination must lie ahead of the current position", 400, code="invalid_destination")
    if not conn.execute("SELECT 1 FROM trail_stops WHERE corridor=? LIMIT 1", (corridor,)).fetchone():
        raise BusinessError("Corridor is missing from the trail register", 404, code="unknown_corridor")

    # Water planning always needs the drinking-water amenity; light/slope bounds
    # still come from the rider preferences in the request.
    prefs = advice.Rider.from_body({**data, "require_water": True})
    requested = online.version(data)
    schema = contracts.negotiate(conn, requested)
    as_of = stops.clock(data)

    eligible, ineligible = qualified_water_points(
        conn, prefs, schema, as_of, corridor, direction, at_m, destination, sign, pace_mps,
    )
    plans, furthest = solve(eligible, at_m, destination, sign, bottle_range, remaining)

    response = {
        "corridor": corridor,
        "direction": direction,
        "at_m": at_m,
        "destination_m": destination,
        "bottle_range_m": bottle_range,
        "remaining_m": remaining,
        "requested_version": requested,
        "served_version": schema["version"] if schema else None,
        "as_of": stops.iso(as_of),
        "water_points": [
            {
                "stop": point["code"],
                "title": point["title"],
                "chainage_m": point["chainage_m"],
                "ahead_m": point["ahead_m"],
                "detour_m": point["route_offset_m"] * 2,
            }
            for point in eligible
        ],
        "ineligible_points": ineligible,
    }
    if not plans:
        return {
            **response,
            "status": "impassable",
            "plans": [],
            "reason": "no_refill_chain_reaches_destination",
            "furthest_reachable_m": furthest,
            "furthest_reachable_chainage_m": at_m + sign * furthest,
        }
    ordered = sorted(
        plans,
        key=lambda plan: (plan.total_detour_m, plan.max_leg_m, len(plan.fills), plan.fills),
    )
    return {
        **response,
        "status": "recommended",
        "plans": [plan.as_dict(eligible) for plan in ordered],
        "recommended": ordered[0].as_dict(eligible),
        "total_detour_m": ordered[0].total_detour_m,
        "max_leg_m": ordered[0].max_leg_m,
    }


def qualified_water_points(conn, prefs, schema, as_of, corridor, direction, at_m, destination, sign, pace_mps):
    """Return water stops that remain qualified at the projected arrival."""
    span = (destination - at_m) * sign
    rows = conn.execute(
        """SELECT *, (chainage_m-?)*? AS ahead_m FROM trail_stops
           WHERE corridor=? AND reach IN (?, 'both')
             AND (chainage_m-?)*? BETWEEN 1 AND ?
           ORDER BY ahead_m, code""",
        (at_m, sign, corridor, direction, at_m, sign, span),
    )
    eligible, ineligible = [], []
    for row in rows:
        station = dict(row)
        ahead = row["ahead_m"]
        if pace_mps is None:
            category, item = advice.evaluate(prefs, station, online.load(conn, station, schema, as_of), ahead)
        else:
            category, item = advice.arrive(
                prefs, station, online.load(conn, station, schema, as_of), ahead, as_of, pace_mps,
            )
        if category == "stops" and station["water"]:
            eligible.append(station)
        else:
            reason = item.get("reason")
            if reason is None:
                reason = "crew_check" if category == "crew_check" else "not_ranked"
            ineligible.append(
                {"stop": station["code"], "ahead_m": ahead, "reason": reason, "flags": item.get("flags", [])}
            )
    return eligible, ineligible


def branch(offset):
    """Round-trip length of a stop's access branch; main-path points have none."""
    return 0 if offset is None else 2 * offset


def prune(states):
    """Keep Pareto-optimal states at the same current route position.

    Every state passed to one call has reached the same candidate, so its
    ``remaining`` range (measured from that position) is directly comparable.
    A state dominates another when it holds at least as much water while its
    longest leg and total detour are no worse. Exact metric ties keep the
    lexicographically first refill sequence for deterministic output.
    """
    best_by_key = {}
    for state in states:
        remaining, max_leg, detour, fills, anchor, current = state
        metric = (remaining, max_leg, detour)
        incumbent = best_by_key.get(metric)
        if incumbent is None or fills < incumbent[3]:
            best_by_key[metric] = state
    candidates = list(best_by_key.values())
    survivors = []
    for state in candidates:
        remaining, max_leg, detour = state[0], state[1], state[2]
        dominated = any(
            other[0] >= remaining
            and other[1] <= max_leg
            and other[2] <= detour
            and (other[0] > remaining or other[1] < max_leg or other[2] < detour)
            for other in candidates
        )
        if not dominated:
            survivors.append(state)
    return survivors


def solve(points, at_m, destination, sign, bottle_range, initial_remaining):
    """Pareto label-setting over the qualified water points.

    State tuple: ``(remaining, longest_leg, total_detour, refill_codes, anchor,
    current)``. The two positions are ``(ahead metres, branch offset or None)``:

    * ``current``  – the candidate just reached, where the bottle is held;
    * ``anchor``   – the last refill point, which bounds the open bottle leg.

    The start position is ``(0, None)`` on the main path. ``remaining`` is the
    real travel distance the current bottle still covers from ``current``.
    Riding past a candidate on the main path spends only the chainage gap and
    never its branch; the branch round trip is paid solely by the fill option,
    which also resets the bottle to its full range and moves the anchor.
    Skipping otherwise leaves the refill anchor in place so the unbroken leg
    keeps growing.
    """
    start = (0, None)
    states = [(initial_remaining, 0, 0, (), start, start)]
    # All positions use ahead-metres relative to the rider's current position,
    # so the initial coasting bound is simply the bottle range held at the start.
    furthest = initial_remaining
    for point in points:
        point_ahead = point["ahead_m"]
        point_branch = branch(point["route_offset_m"])
        current_position = (point_ahead, point["route_offset_m"])
        branched = states
        states = []
        for remaining, max_leg, detour, fills, anchor, current in branched:
            anchor_ahead, anchor_offset = anchor
            main_gap = point_ahead - current[0]
            # The rider can only reach this candidate if the bottle currently
            # held covers the main-path gap from the previous position.
            reachable_now = remaining >= main_gap
            # Option A: ride past on the main path without entering the branch.
            # No branch is paid here, so only the main-path gap spends the bottle.
            if reachable_now:
                leg_if_skip = (point_ahead - anchor_ahead) + branch(anchor_offset)
                states.append((
                    remaining - main_gap,
                    max(max_leg, leg_if_skip),
                    detour,
                    fills,
                    anchor,
                    current_position,
                ))
            else:
                # The bottle runs dry before this point: record how much further
                # along the main path the rider can coast from the current spot.
                furthest = max(furthest, current[0] + remaining)
            # Option B: turn into the branch and fill the bottle to a full range.
            # This requires reaching the point first and a full bottle covering
            # the whole refill leg from the last anchor.
            leg_to_point = (point_ahead - anchor_ahead) + branch(anchor_offset) + point_branch
            if reachable_now and bottle_range >= leg_to_point:
                states.append((
                    bottle_range,
                    max(max_leg, leg_to_point),
                    detour + point_branch,
                    (*fills, point["code"]),
                    current_position,
                    current_position,
                ))
        states = prune(states)

    span = (destination - at_m) * sign
    plans = []
    for remaining, max_leg, detour, fills, anchor, current in states:
        anchor_ahead, anchor_offset = anchor
        # The last bottle leg leaves the refill anchor via its branch and then
        # runs the main path to the destination, which has no branch itself.
        final_leg = (span - anchor_ahead) + branch(anchor_offset)
        # ``remaining`` is measured from the current position; the destination is
        # reached by riding the remaining main path and, if currently at a refill
        # stop, exiting that stop's branch first.
        distance_to_go = (span - current[0]) + branch(current[1])
        # Main-path metres still reachable from the current position.
        furthest = max(furthest, current[0] + max(0, remaining - branch(current[1])))
        if remaining >= distance_to_go:
            plans.append(Plan(
                fills=fills,
                total_detour_m=detour,
                max_leg_m=max(max_leg, final_leg),
                remaining_at_destination_m=remaining - distance_to_go,
            ))
    return prune_plans(plans), min(furthest, span)


def prune_plans(plans):
    keep = []
    for plan in plans:
        if any(
            other is not plan
            and other.total_detour_m <= plan.total_detour_m
            and other.max_leg_m <= plan.max_leg_m
            and (other.total_detour_m < plan.total_detour_m or other.max_leg_m < plan.max_leg_m)
            for other in plans
        ):
            continue
        keep.append(plan)
    return keep
