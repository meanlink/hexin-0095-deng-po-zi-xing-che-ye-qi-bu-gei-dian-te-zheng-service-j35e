"""Publish compatible projections for the app versions still cycling the trail."""
import math
import re

from domain import samples, stops
from runtime.errors import BusinessError

FIELD = re.compile(r"[a-z][a-z0-9_]{1,40}")
VERSION = re.compile(r"([1-9][0-9]{0,2})\.([0-9]{1,3})")
UNITS = {"light": {"lux", "millilux", "foot-candle"}, "slope": {"%", "ratio", "degree"},
         "water": {"boolean"}, "staff_dusk": {"boolean"}}


def request_version(value):
    found = VERSION.fullmatch(value) if isinstance(value, str) else None
    if not found or found[2] != str(int(found[2])):
        raise BusinessError("Feature version must use major.minor numbers", 400, code="bad_version")
    return int(found[1]), int(found[2])


def configure(fields):
    if not isinstance(fields, list) or not 2 <= len(fields) <= len(UNITS):
        raise BusinessError("Define two to four fields", 400, code="bad_fields")
    selected = {}
    attributes = {}
    for field in fields:
        if not isinstance(field, dict):
            raise BusinessError("Contract field must be an object", 400, code="bad_field")
        key, attribute, unit = field.get("field"), field.get("attribute"), field.get("unit")
        if not isinstance(key, str) or not FIELD.fullmatch(key):
            raise BusinessError("Field name needs lowercase letters or digits", 400, code="bad_field")
        if not isinstance(attribute, str) or attribute not in UNITS:
            raise BusinessError("Feature attribute is unsupported", 400, code="bad_attribute")
        if not isinstance(unit, str) or unit not in UNITS[attribute]:
            raise BusinessError("Field unit cannot encode this attribute", 400, code="bad_unit")
        mandatory = stops.boolean(field.get("mandatory"), "mandatory")
        if key in selected or attribute in attributes:
            raise BusinessError("Field names and attributes must be unique", code="field_collision")
        selected[key] = (attribute, unit, mandatory)
        attributes[attribute] = mandatory
    if not all(attributes.get(name) is True for name in samples.METRICS):
        raise BusinessError("Light and slope must remain explicitly mandatory fields", code="missing_physical_metric")
    return selected


def fields(conn, version):
    rows = conn.execute(
        "SELECT field,attribute,unit,mandatory FROM feature_fields WHERE major=? AND minor=? ORDER BY field", version,
    )
    return {row["field"]: (row["attribute"], row["unit"], bool(row["mandatory"])) for row in rows}


def detail(conn, version):
    row = conn.execute("SELECT * FROM feature_contracts WHERE major=? AND minor=?", version).fetchone()
    if not row:
        raise BusinessError("Feature version is missing", 404, code="unknown_contract")
    definitions = fields(conn, version)
    return {**dict(row), "version": f"{version[0]}.{version[1]}", "fields": definitions}


def inspect(conn, data, role):
    return detail(conn, request_version(data.get("version")))


def check_compatible(conn, version, definitions):
    major, minor = version
    if minor == 0:
        return
    previous = detail(conn, (major, minor - 1))
    if previous["state"] != "published":
        raise BusinessError("Previous minor version must be published first", code="predecessor_inactive")
    for name, spec in previous["fields"].items():
        if definitions.get(name) != spec:
            raise BusinessError(f"Minor version changes the existing {name} encoding", code="incompatible_minor")
    for name in definitions.keys() - previous["fields"].keys():
        if definitions[name][2]:
            raise BusinessError(f"New minor field {name} must be optional", code="incompatible_minor")


def draft(conn, data, role):
    version = request_version(data.get("version"))
    if conn.execute("SELECT 1 FROM feature_contracts WHERE major=? AND minor=?", version).fetchone():
        raise BusinessError("Contract versions cannot be edited", code="contract_exists")
    mapping = configure(data.get("fields"))
    check_compatible(conn, version, mapping)
    fingerprint = samples.digest({"version": version, "fields": mapping})
    conn.execute("INSERT INTO feature_contracts VALUES (?,?,'draft',?,NULL)", (*version, fingerprint))
    for name, definition in sorted(mapping.items()):
        conn.execute("INSERT INTO feature_fields VALUES (?,?,?,?,?,?)", (*version, name, *definition))
    return detail(conn, version)


def publish(conn, data, role):
    version = request_version(data.get("version"))
    contract = detail(conn, version)
    if contract["state"] != "draft":
        raise BusinessError("Contract is already published", code="already_published")
    if contract["fingerprint"] != data.get("fingerprint"):
        raise BusinessError("Publication fingerprint does not match draft", code="contract_digest")
    reference = stops.ref(data.get("approval"), "approval")
    if conn.execute("SELECT 1 FROM feature_contracts WHERE attestation=?", (reference,)).fetchone():
        raise BusinessError("Publication approval already used", code="approval_reused")
    conn.execute(
        "UPDATE feature_contracts SET state='published', attestation=? WHERE major=? AND minor=?",
        (reference, *version),
    )
    return detail(conn, version)


def negotiate(conn, requested):
    major, minor = request_version(requested)
    row = conn.execute(
        """SELECT minor FROM feature_contracts WHERE major=? AND minor<=? AND state='published'
           ORDER BY minor DESC LIMIT 1""", (major, minor),
    ).fetchone()
    if row is None:
        return None
    return detail(conn, (major, row["minor"]))


def encode(attribute, target, value):
    if value is None or attribute in ("water", "staff_dusk"):
        return value
    if attribute == "light":
        factor = {"lux": 1, "millilux": 1000, "foot-candle": 1 / 10.7639104167}[target]
        return round(value * factor, 6)
    if target == "degree":
        return round(math.degrees(math.atan(value / 100)), 6)
    return round(value / 100 if target == "ratio" else value, 6)
