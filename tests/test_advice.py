from domain import advice, samples, seed, stops
from tests.support import PatrolTest


class AdviceTests(PatrolTest):
    def recommend(self, **changes):
        return advice.route_advice(self.conn, seed.route(**changes), "viewer")

    def test_stale_staffed_stop_requires_check_in_and_does_not_rank(self):
        result = self.recommend()
        self.assertEqual([row["stop"] for row in result["stops"]], ["PINE-SLUICE"])
        self.assertEqual(result["crew_check"][0]["reasons"], ["light_stale"])

    def test_measurement_error_is_used_in_threshold(self):
        result = self.recommend(min_lux=26)
        pine = next(row for row in result["excluded"] if row["stop"] == "PINE-SLUICE")
        self.assertEqual(pine["reason"], "underlit")

    def test_outdated_format_routes_to_staffed_cabin_only_as_fallback(self):
        result = self.recommend(version="5.0")
        self.assertEqual((result["status"], result["stops"]), ("verify_locally", []))
        self.assertEqual([row["stop"] for row in result["crew_check"]], ["WREN-PATROL"])
        self.assertEqual(result["crew_check"][0]["reasons"], ["unsupported_contract"])

    def test_steep_well_lit_stop_does_not_bypass_slope_rule(self):
        result = self.recommend(require_water=False)
        item = next(row for row in result["excluded"] if row["stop"] == "HILL-ECHO")
        self.assertEqual(item["reason"], "slope_too_steep")

    def test_closing_current_choice_forces_new_advice(self):
        self.recommend(current_stop="PINE-SLUICE")
        stops.condition(self.conn, seed.close_case(), "admin")
        result = self.recommend(current_stop="PINE-SLUICE")
        self.assertEqual(result["continuity"], "prior_choice_unavailable")
        self.assertEqual(result["excluded"][0]["reason"], "patrol_closed")

    def test_only_slight_score_change_preserves_spoken_waypoint(self):
        candidates = {"stops": [{"stop": "PINE-SLUICE", "score": 14.5}, {"stop": "WREN-PATROL", "score": 12.5}]}
        self.assertEqual(advice.keep_current_choice(candidates, "WREN-PATROL"), "kept_for_stability")
        self.assertEqual(candidates["stops"][0]["stop"], "WREN-PATROL")

    def test_comparing_major_versions_shows_same_physical_quality(self):
        response = advice.compare(self.conn, seed.route(alternative="2.0"), "operator")
        pine = next(item for item in response["comparison"] if item["stop"] == "PINE-SLUICE")
        self.assertTrue(pine["compatible"])
        self.assertNotEqual(pine["client_fields"], pine["alternative_fields"])

    def test_invalid_new_light_packet_degrades_next_route_recommendation(self):
        self.recommend()
        samples.receive(self.conn, seed.fixture("bad-light.json"), "operator")
        result = self.recommend()
        self.assertEqual(result["stops"], [])
        pine = next(row for row in result["excluded"] if row["stop"] == "PINE-SLUICE")
        self.assertEqual(pine["flags"], ["light_unit_incompatible"])

    def test_arrival_time_disqualifies_about_to_expire_lighting(self):
        before_expiry = "2030-10-11T06:59:00+08:00"
        self.assertEqual(self.recommend(as_of=before_expiry)["stops"][0]["stop"], "PINE-SLUICE")
        timed = advice.arrival_advice(self.conn, seed.route(pace_kmh=12, as_of=before_expiry), "viewer")
        pine = next(row for row in timed["excluded"] if row["stop"] == "PINE-SLUICE")
        self.assertEqual(pine["arrival_at"], "2030-10-10T23:00:30.000000+00:00")
        self.assertEqual(pine["flags"], ["light_expires_before_arrival"])

    def test_arrival_advice_preserves_good_coverage(self):
        payload = seed.route(pace_kmh=15)
        result = advice.arrival_advice(self.conn, payload, "viewer")
        self.assertEqual(result["stops"][0]["stop"], "PINE-SLUICE")
        self.assertEqual(result["stops"][0]["arrival_at"], "2030-10-10T12:01:12.000000+00:00")
        self.assertEqual(result["stops"][0]["feature_quality"], "measured")
