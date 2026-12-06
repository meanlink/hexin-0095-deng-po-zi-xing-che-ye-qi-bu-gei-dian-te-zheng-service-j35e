from domain import online, samples, seed, stops
from tests.support import PatrolTest


class OnlineTests(PatrolTest):
    def read(self, **changes):
        data = {"stop": "PINE-SLUICE", "version": "1.2", "as_of": seed.AS_OF, **changes}
        return online.fetch(self.conn, data, "viewer")

    def test_cache_is_bound_to_sample_revision(self):
        original = self.read()
        self.assertEqual(original["features"]["lighting_lux"], 27)
        second = self.read()
        self.assertEqual(second["cache"], "hit")
        update = self.sample(sequence=1409, value=32000, measured="2030-10-10T19:20:00+08:00")
        samples.receive(self.conn, update, "operator")
        refreshed = self.read()
        self.assertEqual((refreshed["features"]["lighting_lux"], refreshed["cache"]), (32, "miss"))
        self.assertGreater(refreshed["sample_revision"], original["sample_revision"])

    def test_major_schema_converts_canonical_units_without_evidence_drift(self):
        basic = self.read(version="1.0")
        new = self.read(version="2.0")
        self.assertEqual(new["features"]["illumination_mlx"], 27000)
        self.assertAlmostEqual(new["features"]["gradient_angle"], 1.83284, places=5)
        self.assertEqual(new["evidence"], basic["evidence"])
        self.assertNotEqual(new["schema"], basic["schema"])

    def test_at_exact_ttl_boundary_cache_does_not_leak_old_value(self):
        packet = self.sample(sequence=1405, measured="2030-10-10T08:01:00+08:00", stop="WREN-PATROL")
        samples.receive(self.conn, packet, "operator")
        before = self.read(stop="WREN-PATROL", as_of=seed.AS_OF)
        self.assertEqual(before["quality"], "measured")
        after = self.read(stop="WREN-PATROL", as_of="2030-10-10T20:01:00+08:00")
        self.assertEqual((after["quality"], after["cache"]), ("degraded", "miss"))
        self.assertIsNone(after["features"]["lighting_lux"])

    def test_closure_overrides_warm_cache_and_reports_revision(self):
        self.read()
        stops.condition(self.conn, seed.close_case(), "admin")
        response = self.read()
        self.assertEqual((response["access"], response["features"], response["condition_revision"]), ("closed", {}, 2))
        self.assertEqual(online.prune(self.conn), 1)

    def test_cache_is_bound_to_device_revocation_even_without_new_packet(self):
        good = self.read()
        samples.quarantine_device(self.conn, {"device": "LUX-RANGER", "partner": "NIGHT-PATROL"}, "admin")
        after = self.read()
        self.assertEqual(after["flags"], ["light_source_withdrawn", "compatible_minor"])
        self.assertEqual(after["sample_revision"], good["sample_revision"])
        self.assertNotEqual(after["dev_revision"], good["dev_revision"])

    def test_rewind_does_not_read_newer_cached_projection(self):
        future = self.read(as_of="2030-10-10T20:30:00+08:00")
        previous = self.read()
        self.assertEqual((future["cache"], previous["cache"]), ("miss", "miss"))

    def test_missing_contract_omits_all_typed_fields(self):
        unsupported = self.read(version="7.0")
        self.assertEqual((unsupported["features"], unsupported["cache"]), ({}, "bypass"))
        self.assertEqual(unsupported["flags"], ["unsupported_contract"])

    def test_warm_two_minor_requests_share_negotiated_schema(self):
        report = online.warm(self.conn, seed.route(versions=["1.2", "1.1"], limit=1), "operator")
        self.assertEqual(report["summary"]["1.2"]["miss"], 1)
        self.assertEqual(report["summary"]["1.1"]["hit"], 1)
        self.assertEqual(report["by_stop"][0]["clients"]["1.2"]["served_version"], "1.1")

    def test_warm_unsupported_contract_never_caches_fake_projection(self):
        report = online.warm(self.conn, seed.route(versions=["4.0"], limit=1), "operator")
        self.assertEqual(report["summary"]["4.0"]["bypass"], 1)
        self.assertEqual(online.freshness(self.conn, {"stop": "PINE-SLUICE"}, "operator")["caches"], [])

    def test_warm_closed_curb_never_returns_measured(self):
        self.read()
        stops.condition(self.conn, seed.close_case(), "admin")
        report = online.warm(self.conn, seed.route(versions=["1.1"], limit=1), "operator")
        self.assertEqual(report["by_stop"][0]["clients"]["1.1"]["quality"], "blocked")

    def test_cached_projection_expires_when_already_received_packet_becomes_current(self):
        packet = self.sample(sequence=1450, measured="2030-10-10T20:03:00+08:00", value=45000)
        samples.receive(self.conn, packet, "operator")
        self.assertEqual(self.read()["features"]["lighting_lux"], 27)
        just_before = self.read(as_of="2030-10-10T20:02:59+08:00")
        self.assertEqual((just_before["cache"], just_before["features"]["lighting_lux"]), ("hit", 27))
        changed = self.read(as_of="2030-10-10T20:03:00+08:00")
        self.assertEqual((changed["cache"], changed["features"]["lighting_lux"]), ("miss", 45))

    def test_publishing_new_client_changes_negotiation_without_modifying_samples(self):
        initial = self.read(version="3.0")
        self.assertEqual(initial["flags"], ["unsupported_contract"])
        seed.contract(self.conn, "3.0", seed.MOBILE, "ALPHA-APP")
        enabled = self.read(version="3.0")
        self.assertEqual(enabled["served_version"], "3.0")
        self.assertEqual(enabled["features"]["illumination_mlx"], 27000)
