"""Read-through projections carry stop, sample, device and schema revisions."""
from datetime import datetime, timedelta, timezone
import json

from domain import contracts, samples, stops
from runtime.dispatch import canonical
from runtime.errors import BusinessError

DEFAULT_VERSION = "1.0"
MAX_CACHE_AGE = timedelta(minutes=15)


def version(data):
    return data.get("version", DEFAULT_VERSION)


def active_state(row):
    return "closed" if row["blocked"] else "open"


def quality(data):
    flags = [f"{name}_{reading['quality']}" for name, reading in data.items() if reading["quality"] != "valid"]
    return "measured" if not flags else "degraded", sorted(flags)


def compiled(station, schema, readings):
    kind, reasons = quality(readings)
    canonical_values = {name: measurement["value"] for name, measurement in readings.items()}
    canonical_values.update({"water": bool(station["water"]), "staff_dusk": bool(station["staff_dusk"])})
    projection = {
        key: contracts.encode(attribute, unit, canonical_values[attribute])
        for key, (attribute, unit, unused_mandatory) in schema["fields"].items()
    }
    return {
        "stop": station["code"], "access": "open", "served_version": schema["version"], "schema": schema["fingerprint"],
        "quality": kind, "flags": reasons, "features": projection, "evidence": readings,
    }


def load(conn, station, schema, as_of):
    if station["blocked"]:
        return {"stop": station["code"], "access": "closed", "served_version": None, "quality": "blocked",
                "flags": ["patrol_closed"], "features": {}, "evidence": {}, "cache": "bypass",
                "condition_revision": station["condition_revision"]}
    if schema is None:
        return {"stop": station["code"], "access": "open", "served_version": None, "quality": "degraded",
                "flags": ["unsupported_contract"], "features": {}, "evidence": {}, "cache": "bypass",
                "condition_revision": station["condition_revision"]}
    key = (station["code"], schema["fingerprint"])
    address = stops.iso(as_of)
    check = {
        "condition_revision": station["condition_revision"],
        "sample_revision": samples.sample_head(conn, station["code"]),
        "dev_revision": samples.source_stamp(conn, station["code"]),
    }
    saved = conn.execute(
        "SELECT * FROM online_projections WHERE stop=? AND contract_fingerprint=?", key,
    ).fetchone()
    if (saved and saved["computed_for"] <= address < saved["expires_at"] and
            all(saved[field] == value for field, value in check.items())):
        return {**json.loads(saved["body"]), **check, "cache": "hit"}
    readings = {metric: samples.interval(conn, station["code"], metric, as_of) for metric in sorted(samples.METRICS)}
    body = compiled(station, schema, readings)
    cap = stops.iso(as_of + MAX_CACHE_AGE)
    expires = min([cap, *(record["valid_until"] for record in readings.values() if record.get("valid_until"))])
    conn.execute(
        """INSERT INTO online_projections VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT(stop,contract_fingerprint) DO UPDATE SET
             computed_for=excluded.computed_for, condition_revision=excluded.condition_revision,
             sample_revision=excluded.sample_revision, dev_revision=excluded.dev_revision,
             expires_at=excluded.expires_at,written_at=excluded.written_at,body=excluded.body""",
        (*key, address, check["condition_revision"], check["sample_revision"], check["dev_revision"],
         expires, stops.iso(datetime.now(timezone.utc)), canonical(body)),
    )
    return {**body, **check, "cache": "miss"}


def fetch(conn, data, role):
    station = stops.get(conn, data.get("stop"))
    requested = version(data)
    schema = contracts.negotiate(conn, requested)
    at = stops.clock(data)
    payload = load(conn, station, schema, at)
    if schema and schema["version"] != requested and payload["served_version"]:
        payload["flags"] = [*payload["flags"], "compatible_minor"]
    return {**payload, "requested_version": requested, "as_of": stops.iso(at)}


def freshness(conn, data, role):
    station = stops.get(conn, data.get("stop"))
    rows = conn.execute(
        """SELECT contract_fingerprint,computed_for,expires_at,condition_revision,sample_revision,dev_revision
           FROM online_projections WHERE stop=? ORDER BY contract_fingerprint""", (station["code"],),
    )
    return {
        "stop": station["code"], "access": active_state(station), "condition_revision": station["condition_revision"],
        "sample_revision": samples.sample_head(conn, station["code"]), "caches": [dict(row) for row in rows],
    }


def prune(conn, now=None):
    """Remove abandoned cache rows; a patrol closure invalidates immediately."""
    threshold = stops.iso((now or datetime.now(timezone.utc)) - timedelta(days=2))
    return conn.execute(
        """DELETE FROM online_projections WHERE written_at<? OR EXISTS(
           SELECT 1 FROM trail_stops s WHERE s.code=online_projections.stop AND
             (s.blocked=1 OR s.condition_revision<>online_projections.condition_revision)
        )""", (threshold,),
    ).rowcount


def warm(conn, data, role):
    """Prime route-specific caches and identify withheld, cold and reused projections."""
    route = stops.Route.from_body(data)
    versions = data.get("versions")
    if not isinstance(versions, list) or not 1 <= len(versions) <= 4:
        raise BusinessError("Supply up to four requested client versions", 400, code="warm_version_count")
    at = stops.clock(data)
    negotiated = {requested: contracts.negotiate(conn, requested) for requested in versions
                  if isinstance(requested, str)}
    if len(negotiated) != len(versions):
        raise BusinessError("Warm versions must be unique version strings", 400, code="warm_duplicate_version")
    limit = stops.integer(data.get("limit", 10), "limit", 1, 25)
    summary = {requested: {"hit": 0, "miss": 0, "bypass": 0} for requested in versions}
    by_stop = []
    for station, ahead in route.candidates(conn)[:limit]:
        outcome = {"stop": station["code"], "ahead_m": ahead, "clients": {}}
        for requested, schema in negotiated.items():
            record = load(conn, station, schema, at)
            outcome["clients"][requested] = {
                "served_version": record["served_version"], "quality": record["quality"], "flags": record["flags"],
            }
            summary[requested][record["cache"]] += 1
        by_stop.append(outcome)
    return {"as_of": stops.iso(at), "corridor": route.corridor, "summary": summary, "by_stop": by_stop}
