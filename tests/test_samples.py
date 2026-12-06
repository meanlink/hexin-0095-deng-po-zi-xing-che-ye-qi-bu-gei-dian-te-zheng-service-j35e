from domain import samples, seed, stops
from tests.support import PatrolTest


class SampleTests(PatrolTest):
    def test_normalizes_ratio_millilux_and_foot_candle(self):
        self.assertEqual(samples.convert("light", "millilux", 27000), 27)
        self.assertAlmostEqual(samples.convert("light", "foot-candle", 1), 10.7639104167)
        self.assertEqual(samples.convert("slope", "ratio", .032), 3.2)

    def test_clamp_does_not_convert_lumens_to_lux(self):
        result = samples.receive(self.conn, seed.fixture("bad-light.json"), "operator")
        self.assertEqual(result["quality"], "unit_incompatible")
        evidence = samples.interval(self.conn, "PINE-SLUICE", "light", stops.moment(seed.AS_OF))
        self.assertEqual(evidence["quality"], "unit_incompatible")
        self.assertIsNone(evidence["value"])

    def test_out_of_calibration_reading_keeps_value_out_of_online_features(self):
        body = self.sample(sequence=1410, measured="2030-10-02T10:00:00Z")
        original = samples.receive(self.conn, body, "operator")
        self.assertEqual(original["quality"], "valid")
        bad = samples.receive(self.conn, {**body, "sequence": 1411, "measured": "2030-09-30T23:50:00Z"}, "operator")
        self.assertEqual(bad["quality"], "outside_calibration")
        row = self.conn.execute("SELECT canonical FROM field_samples WHERE sequence=1411").fetchone()
        self.assertIsNone(row["canonical"])

    def test_packet_repeat_is_idempotent_but_changed_number_rejected(self):
        original = self.sample()
        self.assertTrue(samples.receive(self.conn, original, "operator")["duplicate"])
        self.reject("sequence_conflict", samples.receive, {**original, "value": 17000}, "operator")
        self.assertEqual(samples.sample_head(self.conn, original["stop"]), 2)

    def test_wrong_partner_cannot_inject_measurement(self):
        self.reject("wrong_partner", samples.receive, self.sample(partner="OUTSIDE"), "operator")

    def test_head_does_not_read_a_future_sample_using_requested_instant(self):
        samples.receive(self.conn, self.sample(sequence=1404, measured="2030-10-10T20:15:00+08:00", value=7000), "operator")
        reading = samples.interval(self.conn, "PINE-SLUICE", "light", stops.moment(seed.AS_OF))
        self.assertEqual(reading["value"], 27)
        self.assertEqual(reading["valid_until"], "2030-10-10T12:15:00.000000+00:00")

    def test_source_withdrawal_increments_device_stamp_and_invalidates_prior_survey(self):
        before = samples.source_stamp(self.conn, "PINE-SLUICE")
        samples.quarantine_device(self.conn, {"device": "LUX-RANGER", "partner": "NIGHT-PATROL"}, "admin")
        self.assertNotEqual(before, samples.source_stamp(self.conn, "PINE-SLUICE"))
        reading = samples.interval(self.conn, "PINE-SLUICE", "light", stops.moment(seed.AS_OF))
        self.assertEqual(reading["quality"], "source_withdrawn")

    def test_inspection_report_counts_quarantined_packets_even_beyond_display_limit(self):
        samples.receive(self.conn, seed.fixture("bad-light.json"), "operator")
        report = samples.quality_report(
            self.conn, {"stop": "PINE-SLUICE", "as_of": seed.AS_OF, "limit": 1}, "operator",
        )
        self.assertEqual(len(report["packets"]), 1)
        self.assertEqual(report["packets"][0]["desk_state"], "rejected")
        self.assertEqual(report["totals"]["light"], {"usable": 1, "rejected": 1, "withdrawn": 0})

    def test_inspection_report_tracks_source_withdrawal_separately_from_ingest(self):
        samples.quarantine_device(self.conn, {"device": "LUX-RANGER", "partner": "NIGHT-PATROL"}, "admin")
        report = samples.quality_report(self.conn, {"stop": "PINE-SLUICE", "as_of": seed.AS_OF}, "operator")
        self.assertEqual(report["totals"]["light"]["withdrawn"], 1)
        packet = next(row for row in report["packets"] if row["medium"] == "light")
        self.assertEqual((packet["classification"], packet["source_revision"], packet["current_source"]),
                         ("valid", 1, 2))
