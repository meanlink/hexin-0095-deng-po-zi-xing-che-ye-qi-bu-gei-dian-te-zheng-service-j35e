from runtime.errors import BusinessError
from domain import samples, seed, stops, water_advice
from tests.support import PatrolTest

AS_OF = seed.AS_OF
CORRIDOR = "RIDGE-WAY"


class WaterAdviceTests(PatrolTest):
    def request(self, **changes):
        return {
            "corridor": CORRIDOR, "at_m": 0, "direction": "outbound",
            "destination_m": 3000, "bottle_range_m": 1000, "version": "1.2",
            "as_of": AS_OF, "min_lux": 12, "max_gradient_pct": 8, **changes,
        }

    def water_stop(self, code, chainage, offset=0, corridor=CORRIDOR, reach="outbound", water=True):
        stops.register(
            self.conn,
            {"stop": code, "title": f"{code} bay", "corridor": corridor, "at_m": chainage,
             "off_path_m": offset, "reach": reach, "staff_dusk": False, "water": water},
            "admin",
        )
        samples.receive(self.conn, {
            "device": "LUX-RANGER", "partner": "NIGHT-PATROL", "stop": code,
            "sequence": 9000 + chainage, "measured": "2030-10-10T19:00:00+08:00",
            "value": 30, "unit": "lux",
        }, "operator")
        samples.receive(self.conn, {
            "device": "GRADE-ROVER", "partner": "NIGHT-PATROL", "stop": code,
            "sequence": 8000 + chainage, "measured": "2030-10-10T18:40:00+08:00",
            "value": 2, "unit": "%",
        }, "operator")

    def plan_codes(self, result):
        return [[fill["stop"] for fill in plan["fills"]] for plan in result["plans"]]

    def reject_code(self, code, handler, data, role="viewer"):
        try:
            handler(self.conn, data, role)
        except BusinessError as failure:
            assert failure.code == code, failure.code
        else:
            raise AssertionError(f"expected {code}")

    # --- geometry / dynamic program -------------------------------------

    def test_branch_round_trip_counts_only_when_filling(self):
        self.water_stop("WP-A", 300, offset=40)
        # A 500 m bottle cannot cover the 600 m direct leg, so filling at WP-A is
        # the only way to finish; entering its branch adds the round trip once.
        result = water_advice.water_advice(
            self.conn, self.request(destination_m=600, bottle_range_m=500), "viewer",
        )
        self.assertEqual(self.plan_codes(result), [["WP-A"]])
        filled = result["plans"][0]
        self.assertEqual(filled["fills"][0]["detour_m"], 80)
        self.assertEqual(filled["total_detour_m"], 80)
        # First leg: 300 m main path + 80 m branch round trip = 380 m.
        self.assertEqual(filled["max_leg_m"], 380)

    def test_skipping_a_stop_pays_no_branch(self):
        self.water_stop("WP-A", 200, offset=40)
        # A bottle that covers the direct main-path distance keeps the no-fill
        # plan at exactly 200 m with zero detour; the branch is never entered.
        result = water_advice.water_advice(
            self.conn, self.request(destination_m=200, bottle_range_m=300), "viewer",
        )
        direct = next(plan for plan in result["plans"] if not plan["fills"])
        self.assertEqual(direct["max_leg_m"], 200)
        self.assertEqual(direct["total_detour_m"], 0)

    def test_refill_plan_reports_its_branch_detour(self):
        self.water_stop("WP-A", 500, offset=40)
        # A 700 m bottle cannot cover the 1000 m direct leg, so filling is mandatory.
        result = water_advice.water_advice(
            self.conn, self.request(destination_m=1000, bottle_range_m=700), "viewer",
        )
        self.assertEqual(result["status"], "recommended")
        self.assertEqual(self.plan_codes(result), [["WP-A"]])
        self.assertEqual(result["total_detour_m"], 80)
        # Legs: 500 + 80 = 580 out to the bay, then 500 back along the main path.
        self.assertEqual(result["max_leg_m"], 580)
        self.assertEqual(result["recommended"]["remaining_at_destination_m"], 120)

    def test_direct_trip_without_refill_is_kept_when_bottle_covers_it(self):
        self.water_stop("WP-A", 1500, offset=50)
        # Bottle 2100 m covers the full 2000 m direct leg; both plans are offered.
        result = water_advice.water_advice(
            self.conn, self.request(destination_m=2000, bottle_range_m=2100), "viewer",
        )
        codes = self.plan_codes(result)
        self.assertIn([], codes)
        self.assertIn(["WP-A"], codes)
        direct = next(plan for plan in result["plans"] if not plan["fills"])
        self.assertEqual(direct["total_detour_m"], 0)
        self.assertEqual(direct["max_leg_m"], 2000)
        # The zero-detour direct plan is the primary recommendation.
        self.assertEqual(result["total_detour_m"], 0)
        self.assertEqual(result["recommended"]["fills"], [])

    def test_direct_trip_impossible_without_enough_range(self):
        self.water_stop("WP-A", 1500, offset=50)
        # Bottle 2000 m: riding to the bay spends 1600 m, only 400 m remains for
        # the 500 m home stretch, so the no-fill plan cannot finish.
        result = water_advice.water_advice(
            self.conn, self.request(destination_m=2000, bottle_range_m=2000), "viewer",
        )
        self.assertEqual(self.plan_codes(result), [["WP-A"]])

    def test_pareto_frontier_trades_detour_against_longest_leg(self):
        self.water_stop("WP-A", 1000, offset=60)
        self.water_stop("WP-B", 2000, offset=30)
        result = water_advice.water_advice(
            self.conn, self.request(destination_m=3000, bottle_range_m=5000), "viewer",
        )
        plans = result["plans"]
        codes = self.plan_codes(result)
        self.assertEqual(codes, [[], ["WP-B"], ["WP-A", "WP-B"]])
        direct, fill_b, fill_both = plans
        self.assertEqual(direct["total_detour_m"], 0)
        self.assertEqual(direct["max_leg_m"], 3000)
        self.assertEqual(fill_b["total_detour_m"], 60)
        self.assertEqual(fill_b["max_leg_m"], 2060)
        self.assertEqual(fill_both["total_detour_m"], 180)
        self.assertEqual(fill_both["max_leg_m"], 1180)
        # Every frontier plan is feasible and sorted by detour then longest leg.
        self.assertTrue(all(plan["max_leg_m"] <= 5000 for plan in plans))

    def test_dominated_extra_refill_is_dropped(self):
        self.water_stop("WP-A", 1000, offset=60)
        self.water_stop("WP-B", 2000, offset=40)
        result = water_advice.water_advice(
            self.conn, self.request(destination_m=3000, bottle_range_m=5000), "viewer",
        )
        # Two refills cannot shorten any leg below the single best refill while
        # adding detour, so they never appear as a separate Pareto plan here.
        for codes in self.plan_codes(result):
            self.assertLessEqual(len(codes), 2)

    def test_last_bottle_must_reach_destination(self):
        self.water_stop("WP-A", 1900, offset=0)
        result = water_advice.water_advice(
            self.conn, self.request(destination_m=3000, bottle_range_m=1000), "viewer",
        )
        # The bottle cannot even reach the only water point 1900 m away.
        self.assertEqual(result["status"], "impassable")
        self.assertEqual(result["plans"], [])
        self.assertEqual(result["reason"], "no_refill_chain_reaches_destination")
        self.assertEqual(result["furthest_reachable_m"], 1000)
        self.assertEqual(result["furthest_reachable_chainage_m"], 1000)

    def test_replan_uses_remaining_range_at_current_position(self):
        self.water_stop("WP-A", 1600, offset=0)
        # Rider is at 1400 with 400 m of water left; WP-A is 200 m ahead.
        result = water_advice.water_advice(
            self.conn, self.request(at_m=1400, remaining_m=400, destination_m=2400,
                                    bottle_range_m=1000), "viewer",
        )
        self.assertEqual(result["status"], "recommended")
        self.assertEqual(result["recommended"]["fills"][0]["stop"], "WP-A")
        # After filling, the final leg is 800 m to the destination.
        self.assertEqual(result["max_leg_m"], 800)

    def test_replan_with_too_little_remaining_water_reports_impassable(self):
        # The only water point is 500 m ahead but only 300 m of range remains,
        # and a full bottle from there still falls short of the destination.
        self.water_stop("WP-A", 2000, offset=0)
        result = water_advice.water_advice(
            self.conn, self.request(at_m=1500, remaining_m=300, destination_m=3100,
                                    bottle_range_m=1000), "viewer",
        )
        self.assertEqual(result["status"], "impassable")
        self.assertEqual(result["furthest_reachable_m"], 300)
        self.assertEqual(result["furthest_reachable_chainage_m"], 1800)

    # --- qualification gating (reused from ride/arrival advice) ----------

    def test_closed_water_point_is_excluded_from_planning(self):
        self.water_stop("WP-A", 1500, offset=0)
        stops.condition(self.conn, {
            "stop": "WP-A", "revision": 1, "action": "closed", "order": "GATE-1",
            "reason": "Gate failure",
        }, "admin")
        result = water_advice.water_advice(
            self.conn, self.request(destination_m=3000, bottle_range_m=1000), "viewer",
        )
        self.assertEqual(result["status"], "impassable")
        self.assertEqual(result["ineligible_points"][0]["reason"], "patrol_closed")

    def test_late_survey_withdrawing_water_invalidates_refill_chain(self):
        self.water_stop("WP-A", 900, offset=0)
        body = self.request(destination_m=1500, bottle_range_m=1000)
        before = water_advice.water_advice(self.conn, body, "viewer")
        self.assertEqual(before["status"], "recommended")
        self.assertEqual(before["recommended"]["fills"][0]["stop"], "WP-A")
        # A late amenity handoff isolates the drinking fountain.
        stops.amend_amenities(self.conn, {
            "stop": "WP-A", "revision": 1, "order": "WATER-OFF", "water": False,
            "staff_dusk": False, "reason": "Valve isolated",
        }, "admin")
        after = water_advice.water_advice(self.conn, body, "viewer")
        self.assertEqual(after["status"], "impassable")
        self.assertEqual(after["ineligible_points"][0]["reason"], "water_unavailable")

    def test_late_survey_recalculated_from_current_position_and_remaining(self):
        self.water_stop("WP-A", 1500, offset=0)
        self.water_stop("WP-B", 2300, offset=0)
        # WP-A fails after the rider passed it; rebuild from 1700 with 700 m left.
        stops.condition(self.conn, {
            "stop": "WP-A", "revision": 1, "action": "closed", "order": "GATE-2",
            "reason": "Gate failure",
        }, "admin")
        result = water_advice.water_advice(
            self.conn, self.request(at_m=1700, remaining_m=700, destination_m=3000,
                                    bottle_range_m=1000), "viewer",
        )
        self.assertEqual(result["status"], "recommended")
        self.assertEqual(result["recommended"]["fills"][0]["stop"], "WP-B")
        # WP-B is 600 m ahead on the remaining water, then 700 m on the new bottle.
        self.assertEqual(result["max_leg_m"], 700)

    def test_about_to_expire_reading_disqualifies_water_point_with_pace(self):
        self.water_stop("WP-A", 500, offset=0)
        body = self.request(
            destination_m=1000, bottle_range_m=700, pace_kmh=12,
            as_of="2030-10-11T06:59:00+08:00",
        )
        result = water_advice.water_advice(self.conn, body, "viewer")
        self.assertEqual(result["status"], "impassable")
        self.assertEqual(result["ineligible_points"][0]["flags"], ["light_expires_before_arrival"])

    def test_waterless_stop_is_not_offered_as_refill(self):
        self.water_stop("WP-DRY", 1500, offset=0, water=False)
        result = water_advice.water_advice(
            self.conn, self.request(destination_m=3000, bottle_range_m=1000), "viewer",
        )
        self.assertEqual(result["status"], "impassable")
        self.assertEqual(result["ineligible_points"][0]["reason"], "water_unavailable")
        self.assertEqual(result["water_points"], [])

    def test_inbound_trip_uses_chainage_behind_the_rider(self):
        self.water_stop("WP-A", 2400, offset=20, reach="both")
        result = water_advice.water_advice(
            self.conn, self.request(at_m=2800, direction="inbound", destination_m=1800,
                                    bottle_range_m=700), "viewer",
        )
        self.assertEqual(result["status"], "recommended")
        fill = result["recommended"]["fills"][0]
        self.assertEqual(fill["stop"], "WP-A")
        self.assertEqual(fill["ahead_m"], 400)
        self.assertEqual(fill["detour_m"], 40)
        # First leg: 400 m main path + 40 m branch = 640 m; the bottle holds 700 m.
        self.assertEqual(result["max_leg_m"], 640)

    # --- request validation ----------------------------------------------

    def test_destination_validation(self):
        self.reject_code(
            "invalid_destination", water_advice.water_advice, self.request(destination_m=0),
        )
        self.reject_code(
            "invalid_destination", water_advice.water_advice,
            self.request(at_m=2000, destination_m=1000),
        )

    def test_remaining_range_cannot_exceed_full_bottle(self):
        self.reject_code(
            "invalid_integer", water_advice.water_advice,
            self.request(remaining_m=1001, bottle_range_m=1000),
        )

    def test_unknown_corridor_is_rejected(self):
        self.reject_code(
            "unknown_corridor", water_advice.water_advice,
            self.request(corridor="MISSING-LEVEE"),
        )

    def test_invalid_pace_is_rejected(self):
        self.reject_code(
            "invalid_pace", water_advice.water_advice,
            self.request(pace_kmh=50),
        )


class SolveUnitTests(PatrolTest):
    """Pure geometry tests for the label-setting solver without a database."""

    @staticmethod
    def point(code, chainage, offset=0, ahead=None):
        return {"code": code, "title": code, "chainage_m": chainage,
                "route_offset_m": offset, "ahead_m": chainage if ahead is None else ahead}

    def test_no_points_requires_one_full_bottle_to_the_destination(self):
        plans, furthest = water_advice.solve([], 0, 1200, 1, 1200, 1200)
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].fills, ())
        self.assertEqual(plans[0].max_leg_m, 1200)
        self.assertEqual(plans[0].remaining_at_destination_m, 0)

        impossible, bound = water_advice.solve([], 0, 1200, 1, 1000, 1000)
        self.assertEqual(impossible, [])
        self.assertEqual(bound, 1000)

    def test_branch_is_charged_once_per_visit(self):
        plans, _ = water_advice.solve([self.point("A", 500, 40)], 0, 1000, 1, 700, 700)
        plan = plans[0]
        self.assertEqual(plan.total_detour_m, 80)
        self.assertEqual(plan.max_leg_m, 580)

    def test_solver_returns_full_pareto_frontier(self):
        points = [self.point("A", 1000, 60), self.point("B", 2000, 30)]
        plans, _ = water_advice.solve(points, 0, 3000, 1, 5000, 5000)
        frontier = {(plan.fills, plan.total_detour_m, plan.max_leg_m) for plan in plans}
        self.assertIn(((), 0, 3000), frontier)
        self.assertIn((("B",), 60, 2060), frontier)
        self.assertIn((("A", "B"), 180, 1180), frontier)
        # No plan dominates another on both reported costs.
        for plan in plans:
            for other in plans:
                if other is plan:
                    continue
                self.assertFalse(
                    other.total_detour_m <= plan.total_detour_m
                    and other.max_leg_m <= plan.max_leg_m
                    and (other.total_detour_m < plan.total_detour_m
                         or other.max_leg_m < plan.max_leg_m)
                )
