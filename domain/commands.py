"""Operations for the night patrol, survey desk and rider client."""
from domain import advice, contracts, online, samples, stops, water_advice

ADMIN = {"admin"}
FIELD = {"admin", "operator"}
RIDER = {*FIELD, "viewer"}

OPERATIONS = {
    "register-stop": (stops.register, ADMIN),
    "access-order": (stops.condition, ADMIN),
    "amenity-order": (stops.amend_amenities, ADMIN),
    "stop-ledger": (stops.inspect, FIELD),
    "register-device": (samples.add_device, ADMIN),
    "withdraw-device": (samples.quarantine_device, ADMIN),
    "submit-survey": (samples.receive, FIELD),
    "survey-evidence": (samples.survey, FIELD),
    "survey-report": (samples.quality_report, FIELD),
    "draft-contract": (contracts.draft, FIELD),
    "show-contract": (contracts.inspect, FIELD),
    "publish-contract": (contracts.publish, ADMIN),
    "read-features": (online.fetch, RIDER),
    "freshness-desk": (online.freshness, FIELD),
    "warm-route": (online.warm, FIELD),
    "ride-advice": (advice.route_advice, RIDER),
    "arrival-advice": (advice.arrival_advice, RIDER),
    "water-advice": (water_advice.water_advice, RIDER),
    "compare-clients": (advice.compare, FIELD),
}
NO_REPLAY = {"stop-ledger","survey-evidence","show-contract","read-features","freshness-desk","ride-advice","compare-clients",
             "survey-report","warm-route","arrival-advice","water-advice"}


def worker_once(conn):
    return online.prune(conn)
