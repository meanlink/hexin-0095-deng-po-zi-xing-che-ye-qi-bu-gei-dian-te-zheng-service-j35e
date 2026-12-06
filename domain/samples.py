"""Calibrated surveys, immutable packets, and quality-aware online selection."""
from datetime import timedelta
from hashlib import sha256
import math

from domain import stops
from runtime.dispatch import canonical
from runtime.errors import BusinessError

METRICS = {"light", "slope"}
TTL = {"light": timedelta(hours=12), "slope": timedelta(days=30)}
MAX_CALIBRATION_ERROR = {"light": 2.0, "slope": 0.6}


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def device(conn, reference):
    key = stops.ref(reference, "device")
    row = conn.execute("SELECT * FROM survey_devices WHERE reference=?", (key,)).fetchone()
    if not row:
        raise BusinessError("Survey device is unregistered", 404, code="unknown_device")
    return dict(row)


def add_device(conn, data, role):
    reference = stops.ref(data.get("device"), "device")
    medium = data.get("metric")
    if not isinstance(medium, str) or medium not in METRICS:
        raise BusinessError("Device measures light or slope", 400, code="unknown_metric")
    partner = stops.ref(data.get("partner"), "partner")
    since = stops.moment(data.get("valid_from"))
    expiry = stops.moment(data.get("expires"))
    error = stops.numeric(data.get("max_error"), "max_error")
    if not 0 <= error <= MAX_CALIBRATION_ERROR[medium] or expiry <= since:
        raise BusinessError("Device calibration window or error bound is invalid", code="bad_calibration")
    if conn.execute("SELECT 1 FROM survey_devices WHERE reference=?", (reference,)).fetchone():
        raise BusinessError("Device registration cannot be overwritten", code="device_registered")
    conn.execute(
        """INSERT INTO survey_devices(reference,partner,medium,valid_from,expires,calibration_error)
           VALUES (?,?,?,?,?,?)""", (reference, partner, medium, stops.iso(since), stops.iso(expiry), error),
    )
    return device(conn, reference)


def quarantine_device(conn, data, role):
    row = device(conn, data.get("device"))
    if row["partner"] != stops.ref(data.get("partner"), "partner"):
        raise BusinessError("Device partner cannot be reassigned", 403, code="wrong_partner")
    if row["withdrawn"]:
        raise BusinessError("Device already withdrawn", code="source_withdrawn")
    conn.execute(
        "UPDATE survey_devices SET withdrawn=1,source_revision=source_revision+1 WHERE reference=?", (row["reference"],),
    )
    return device(conn, row["reference"])


def convert(metric, unit, value):
    if metric == "light":
        result = {"lux": value, "millilux": value / 1000, "foot-candle": value * 10.7639104167}.get(unit)
        bounds = (0, 200_000)
    else:
        if unit == "degree":
            result = math.tan(math.radians(value)) * 100 if abs(value) < 60 else None
        else:
            result = value if unit == "%" else value * 100 if unit == "ratio" else None
        bounds = (0, 50)
    return result if result is not None and bounds[0] <= result <= bounds[1] else None


def receive(conn, data, role):
    reading = device(conn, data.get("device"))
    if reading["partner"] != stops.ref(data.get("partner"), "partner"):
        raise BusinessError("Survey packet partner does not match registration", 403, code="wrong_partner")
    if reading["withdrawn"]:
        raise BusinessError("Withdrawn device cannot supply new readings", code="source_withdrawn")
    station = stops.get(conn, data.get("stop"))
    seq = stops.integer(data.get("sequence"), "sequence", 1, 1_000_000_000)
    utc = stops.iso(stops.moment(data.get("measured")))
    value = stops.numeric(data.get("value"), "value")
    unit = stops.string(data.get("unit"), "unit", 32)
    normalized = convert(reading["medium"], unit, value)
    if normalized is None:
        quality = "unit_incompatible"
    elif not reading["valid_from"] <= utc < reading["expires"]:
        quality, normalized = "outside_calibration", None
    else:
        quality = "valid"
    key = (reading["reference"], seq)
    fingerprint = digest([station["code"], utc, value, unit])
    existing = conn.execute(
        "SELECT checksum,classification FROM field_samples WHERE monument=? AND sequence=?", key,
    ).fetchone()
    if existing:
        if existing["checksum"] != fingerprint:
            raise BusinessError("Survey packet number identifies immutable data", code="sequence_conflict")
        return {"device": key[0], "sequence": seq, "quality": existing["classification"], "duplicate": True}
    conn.execute(
        "INSERT INTO field_samples VALUES (?,?,?,?,?,?,?,?,?,?)",
        (*key, station["code"], utc, value, unit, normalized, reading["source_revision"], quality, fingerprint),
    )
    conn.execute(
        """INSERT INTO survey_heads VALUES (?,1) ON CONFLICT(stop)
           DO UPDATE SET revision=revision+1""", (station["code"],),
    )
    return {"device": key[0], "sequence": seq, "quality": quality, "duplicate": False}


def sample_head(conn, stop):
    row = conn.execute("SELECT revision FROM survey_heads WHERE stop=?", (stop,)).fetchone()
    return row["revision"] if row else 0


def source_stamp(conn, stop):
    rows = conn.execute(
        """SELECT DISTINCT d.reference,d.source_revision FROM survey_devices d
           JOIN field_samples m ON m.monument=d.reference WHERE m.stop=? ORDER BY d.reference""", (stop,),
    )
    return digest([tuple(row) for row in rows])


def interval(conn, stop, metric, as_of):
    at = stops.iso(as_of)
    next_reading = conn.execute(
        """SELECT MIN(m.measured) AS measured
           FROM field_samples m JOIN survey_devices d ON d.reference=m.monument
           WHERE m.stop=? AND d.medium=? AND m.measured>?""", (stop, metric, at),
    ).fetchone()["measured"]
    rows = conn.execute(
        """SELECT m.*, d.withdrawn, d.calibration_error, d.expires
           FROM field_samples m JOIN survey_devices d ON d.reference=m.monument
           WHERE stop=? AND d.medium=? AND m.measured<=?
           ORDER BY m.measured DESC,d.calibration_error, m.monument,m.sequence DESC LIMIT 1""", (stop, metric, at),
    )
    row = rows.fetchone()
    if row is None:
        return {"quality": "missing", "valid_until": next_reading}
    measured = stops.moment(row["measured"])
    expires = min(stops.iso(measured + TTL[metric]), row["expires"])
    valid_until = min([value for value in (next_reading, expires) if value and value > at], default=None)
    quality = row["classification"]
    if row["withdrawn"]:
        quality = "source_withdrawn"
    elif quality == "valid" and at >= expires:
        quality = "stale"
    value = row["canonical"] if quality == "valid" else None
    return {"quality": quality, "value": value, "observed": row["measured"], "source": row["monument"],
            "sequence": row["sequence"], "error_bound": row["calibration_error"], "valid_until": valid_until}


def survey(conn, data, role):
    station = stops.get(conn, data.get("stop"))
    at = stops.clock(data)
    return {"stop": station["code"], "as_of": stops.iso(at), "revision": sample_head(conn, station["code"]),
            "metrics": {name: interval(conn, station["code"], name, at) for name in sorted(METRICS)}}


def quality_report(conn, data, role):
    """Report the latest inspection-window inputs with separate acquisition and trust flags."""
    station = stops.get(conn, data.get("stop"))
    end = stops.clock(data)
    hours = stops.integer(data.get("hours", 24), "hours", 1, 168)
    cap = stops.integer(data.get("limit", 15), "limit", 1, 50)
    cut = (stops.iso(end - timedelta(hours=hours)), stops.iso(end))
    recorded = conn.execute(
        """SELECT m.monument,m.sequence,m.measured,m.observed_unit,m.classification,m.source_revision,
                  d.medium,d.withdrawn,d.source_revision AS current_source
           FROM field_samples m JOIN survey_devices d ON d.reference=m.monument
           WHERE m.stop=? AND m.measured>? AND m.measured<=?
           ORDER BY m.measured DESC,m.monument,m.sequence DESC""",
        (station["code"], *cut),
    )
    totals = {metric: {"usable": 0, "rejected": 0, "withdrawn": 0} for metric in sorted(METRICS)}
    details = []
    for item in recorded:
        reason = "withdrawn" if item["withdrawn"] else "usable" if item["classification"] == "valid" else "rejected"
        totals[item["medium"]][reason] += 1
        if len(details) < cap:
            details.append({**dict(item), "desk_state": reason})
    return {"stop": station["code"], "from": cut[0], "to": cut[1], "totals": totals, "packets": details}
