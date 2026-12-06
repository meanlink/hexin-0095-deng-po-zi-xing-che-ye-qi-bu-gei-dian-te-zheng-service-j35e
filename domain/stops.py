"""Lane-facing trail stops and authoritative access conditions."""
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re

from runtime.errors import BusinessError

REFERENCE = re.compile(r"[A-Z][A-Z0-9-]{1,39}")
DIRECTION = {"outbound", "inbound"}
REACH = {*DIRECTION, "both"}


def ref(value, label):
    if not isinstance(value, str) or not REFERENCE.fullmatch(value):
        raise BusinessError(f"{label} must be a coded reference", 400, code="invalid_reference")
    return value


def string(value, label, cap=180):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= cap:
        raise BusinessError(f"{label} must contain up to {cap} characters", 400, code="invalid_text")
    return " ".join(value.split())


def integer(value, label, low, high):
    if type(value) is not int or not low <= value <= high:
        raise BusinessError(f"{label} must be between {low} and {high}", 400, code="invalid_integer")
    return value


def numeric(value, label):
    try:
        normalized = float(value)
    except (ValueError, TypeError, OverflowError):
        normalized = float("nan")
    if type(value) not in (int, float) or not math.isfinite(normalized):
        raise BusinessError(f"{label} needs a finite number", 400, code="invalid_number")
    return normalized


def boolean(value, label):
    if type(value) is not bool:
        raise BusinessError(f"{label} needs true or false", 400, code="invalid_boolean")
    return value


def moment(value):
    try:
        if not isinstance(value, str) or "T" not in value:
            raise ValueError("not an ISO datetime")
        result = datetime.fromisoformat(value)
        if result.tzinfo is None:
            raise ValueError("no timezone")
        return result.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise BusinessError("Timestamp requires a valid date, time and offset", 400, code="invalid_time") from None


def iso(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def clock(data):
    return moment(data["as_of"]) if "as_of" in data else datetime.now(timezone.utc)


def get(conn, key):
    row = conn.execute("SELECT * FROM trail_stops WHERE code=?", (ref(key, "stop"),)).fetchone()
    if not row:
        raise BusinessError("Stop is missing from the trail register", 404, code="unknown_stop")
    return dict(row)


def register(conn, data, role):
    key = ref(data.get("stop"), "stop")
    title = string(data.get("title"), "title", 90)
    corridor = ref(data.get("corridor"), "corridor")
    chainage = integer(data.get("at_m"), "at_m", 0, 1_000_000)
    offset = integer(data.get("off_path_m"), "off_path_m", 0, 2000)
    reach = data.get("reach")
    if not isinstance(reach, str) or reach not in REACH:
        raise BusinessError("Stop side must be inbound, outbound or both", 400, code="invalid_side")
    staff = boolean(data.get("staff_dusk"), "staff_dusk")
    water = boolean(data.get("water"), "water")
    if conn.execute(
        """SELECT 1 FROM trail_stops WHERE code=? OR (
           corridor=? AND chainage_m=? AND (reach=? OR reach='both' OR ?='both')
        )""", (key, corridor, chainage, reach, reach),
    ).fetchone():
        raise BusinessError("Stop overlaps an existing side at this chainage", code="stop_conflict")
    conn.execute(
        """INSERT INTO trail_stops(code,title,corridor,chainage_m,reach,route_offset_m,staff_dusk,water)
           VALUES (?,?,?,?,?,?,?,?)""", (key, title, corridor, chainage, reach, offset, staff, water),
    )
    return get(conn, key)


def condition(conn, data, role):
    current = get(conn, data.get("stop"))
    revision = integer(data.get("revision"), "revision", 1, 1_000_000_000)
    if current["condition_revision"] != revision:
        raise BusinessError("Patrol is looking at an old stop condition", code="condition_changed")
    action = data.get("action")
    if action not in ("open", "closed"):
        raise BusinessError("Access order must open or close a stop", 400, code="invalid_access_action")
    blocked = action == "closed"
    if current["blocked"] == blocked:
        raise BusinessError("Stop is already in the requested access state", code="no_condition_change")
    reference = ref(data.get("order"), "order")
    reason = string(data.get("reason"), "reason")
    inspection = None
    if not blocked:
        inspection = ref(data.get("inspection"), "inspection")
        if conn.execute("SELECT 1 FROM access_orders WHERE inspection=?", (inspection,)).fetchone():
            raise BusinessError("Reopening inspection already used", code="inspection_reused")
    check_order(conn, reference)
    conn.execute(
        "INSERT INTO access_orders VALUES (?,?,?,?,?,?,?)",
        (reference, current["code"], revision, revision + 1, action, reason, inspection),
    )
    conn.execute(
        "UPDATE trail_stops SET blocked=?, condition_revision=? WHERE code=?",
        (int(blocked), revision + 1, current["code"]),
    )
    return get(conn, current["code"])


def inspect(conn, data, role):
    current = get(conn, data.get("stop"))
    history = conn.execute("SELECT * FROM access_orders WHERE stop=? ORDER BY new_revision", (current["code"],))
    amenities = conn.execute("SELECT * FROM amenity_orders WHERE stop=? ORDER BY new_revision", (current["code"],))
    return {"stop": current, "orders": [dict(item) for item in history],
            "amenity_handoffs": [dict(item) for item in amenities]}


@dataclass(frozen=True)
class Route:
    corridor: str
    at_m: int
    direction: str
    max_ahead_m: int
    max_detour_m: int

    @classmethod
    def from_body(cls, data):
        direction = data.get("direction")
        if not isinstance(direction, str) or direction not in DIRECTION:
            raise BusinessError("Choose outbound or inbound cycle direction", 400, code="invalid_direction")
        return cls(
            ref(data.get("corridor"), "corridor"), integer(data.get("at_m"), "at_m", 0, 1_000_000),
            direction, integer(data.get("max_ahead_m", 4000), "max_ahead_m", 1, 50_000),
            integer(data.get("max_detour_m", 350), "max_detour_m", 0, 2000),
        )

    def candidates(self, conn):
        sign = 1 if self.direction == "outbound" else -1
        return [
            (dict(row), row["ahead_m"])
            for row in conn.execute(
                """SELECT *, (chainage_m-?)*? AS ahead_m FROM trail_stops
                   WHERE corridor=? AND reach IN (?, 'both') AND route_offset_m<=?
                     AND ((chainage_m-?)*?) BETWEEN 0 AND ?
                   ORDER BY ahead_m,code LIMIT 200""",
                (self.at_m, sign, self.corridor, self.direction, self.max_detour_m,
                 self.at_m, sign, self.max_ahead_m),
            )
        ]


def check_order(conn, reference):
    known = conn.execute(
        """SELECT reference FROM access_orders WHERE reference=?
           UNION ALL SELECT reference FROM amenity_orders WHERE reference=?""", (reference, reference),
    ).fetchone()
    if known:
        raise BusinessError("Patrol order number already used", code="order_reused")


def amend_amenities(conn, data, role):
    """Apply a crew handoff such as locking a drinking fountain or leaving a watch."""
    station = get(conn, data.get("stop"))
    expected = integer(data.get("revision"), "revision", 1, 1_000_000_000)
    if station["condition_revision"] != expected:
        raise BusinessError("Crew handoff references an obsolete condition", code="condition_changed")
    water = boolean(data.get("water"), "water")
    staffed = boolean(data.get("staff_dusk"), "staff_dusk")
    if water == station["water"] and staffed == station["staff_dusk"]:
        raise BusinessError("Crew handoff would leave both services unchanged", code="amenities_unchanged")
    refnum = ref(data.get("order"), "order")
    check_order(conn, refnum)
    explanation = string(data.get("reason"), "reason")
    conn.execute(
        "INSERT INTO amenity_orders VALUES (?,?,?,?,?,?,?,?,?)",
        (refnum, station["code"], expected, expected + 1, station["water"], int(water),
         station["staff_dusk"], int(staffed), explanation),
    )
    conn.execute(
        "UPDATE trail_stops SET water=?,staff_dusk=?,condition_revision=? WHERE code=?",
        (int(water), int(staffed), expected + 1, station["code"]),
    )
    return get(conn, station["code"])
