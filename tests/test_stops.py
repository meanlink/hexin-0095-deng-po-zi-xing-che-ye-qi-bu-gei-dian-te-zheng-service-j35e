from domain import seed, stops
from tests.support import PatrolTest


class StopTests(PatrolTest):
    def test_opposite_side_cannot_be_routed_outbound(self):
        route = stops.Route.from_body(seed.route(at_m=500))
        self.assertNotIn("OLD-TOW", [row["code"] for row, ahead in route.candidates(self.conn)])

    def test_inbound_traversal_excludes_stops_behind_the_rider(self):
        route = stops.Route.from_body(seed.route(at_m=1000, direction="inbound"))
        result = route.candidates(self.conn)
        self.assertEqual([(row["code"], ahead) for row, ahead in result], [("OLD-TOW", 380)])

    def test_symmetric_stop_overlaps_registered_single_side(self):
        current = seed.fixture("stops.json")[1]
        self.reject("stop_conflict", stops.register, {**current, "stop": "WR-NEW", "reach": "both"})

    def test_closing_stop_increments_revision_and_records_order(self):
        closed = stops.condition(self.conn, seed.close_case(), "admin")
        self.assertEqual((closed["blocked"], closed["condition_revision"]), (1, 2))
        ledger = stops.inspect(self.conn, {"stop": "PINE-SLUICE"}, "operator")
        self.assertEqual(ledger["orders"][0]["reference"], "RAMP-LOCK")

    def test_reopen_requires_current_revision_and_new_inspection(self):
        order = seed.close_case()
        stops.condition(self.conn, order, "admin")
        current = {**order, "order": "RAMP-REOPEN", "action": "open", "inspection": "PATROL-40"}
        self.reject("condition_changed", stops.condition, current)
        reopened = stops.condition(self.conn, {**current, "revision": 2}, "admin")
        self.assertEqual((reopened["blocked"], reopened["condition_revision"]), (0, 3))

    def test_reopening_without_patrol_inspection_is_refused(self):
        order = seed.close_case()
        stops.condition(self.conn, order, "admin")
        self.reject("invalid_reference", stops.condition, {**order, "action": "open", "revision": 2})

    def test_detour_limit_applies_before_measurement_query(self):
        route = stops.Route.from_body(seed.route(max_detour_m=30))
        self.assertEqual([row["code"] for row, ahead in route.candidates(self.conn)], ["PINE-SLUICE"])

    def amendment(self, **changes):
        return {"stop": "PINE-SLUICE", "revision": 1, "order": "WATER-DOWN", "water": False, "staff_dusk": False,
                "reason": "Supply valve is isolated for repair", **changes}

    def test_amenity_change_invalidates_projected_water_and_old_access_order(self):
        from domain import online
        query = {"stop": "PINE-SLUICE", "version": "1.1", "as_of": seed.AS_OF}
        self.assertTrue(online.fetch(self.conn, query, "viewer")["features"]["has_water"])
        changed = stops.amend_amenities(self.conn, self.amendment(), "admin")
        self.assertEqual(changed["condition_revision"], 2)
        after = online.fetch(self.conn, query, "viewer")
        self.assertEqual((after["cache"], after["features"]["has_water"]), ("miss", False))
        self.reject("condition_changed", stops.condition, seed.close_case())

    def test_access_and_amenity_tickets_share_unique_patrol_receipts(self):
        stops.condition(self.conn, seed.close_case(), "admin")
        self.reject("order_reused", stops.amend_amenities, self.amendment(order="RAMP-LOCK", revision=2))

    def test_amenity_order_retains_previous_handoff_in_chronological_order(self):
        stops.amend_amenities(self.conn, self.amendment(), "admin")
        stops.amend_amenities(self.conn, self.amendment(order="WATER-BACK", revision=2, water=True), "admin")
        ledger = stops.inspect(self.conn, {"stop": "PINE-SLUICE"}, "operator")
        actual = [(row["reference"], row["previous_water"], row["next_water"]) for row in ledger["amenity_handoffs"]]
        self.assertEqual(actual, [("WATER-DOWN", 1, 0), ("WATER-BACK", 0, 1)])
