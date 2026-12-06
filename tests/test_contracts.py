from domain import contracts, seed
from tests.support import PatrolTest


class ContractTests(PatrolTest):
    def test_newest_published_minor_not_exceed_request(self):
        self.assertEqual(contracts.negotiate(self.conn, "1.2")["version"], "1.1")
        self.assertEqual(contracts.negotiate(self.conn, "1.0")["version"], "1.0")
        self.assertNotIn("has_water", contracts.negotiate(self.conn, "1.0")["fields"])

    def test_missing_major_never_crosses_into_other_major(self):
        self.assertIsNone(contracts.negotiate(self.conn, "3.0"))

    def test_minor_cannot_change_slope_discriminator(self):
        mapping = [{**datum, "unit": "degree"} if datum["attribute"] == "slope" else datum for datum in seed.BASIC]
        self.reject("incompatible_minor", contracts.draft, {"version": "1.2", "fields": [*mapping, seed.WATER]})

    def test_minor_cannot_make_new_field_mandatory(self):
        new_field = {"field": "crew_here", "attribute": "staff_dusk", "unit": "boolean", "mandatory": True}
        mapping = [*seed.BASIC, seed.WATER, new_field]
        self.reject("incompatible_minor", contracts.draft, {"version": "1.2", "fields": mapping})

    def test_draft_major_not_negotiated_until_reviewed(self):
        v3 = contracts.draft(self.conn, {"version": "3.0", "fields": seed.MOBILE}, "operator")
        self.assertIsNone(contracts.negotiate(self.conn, "3.1"))
        self.reject("contract_digest", contracts.publish, {
            "version": "3.0", "fingerprint": "stale review", "approval": "SEAL-THREE",
        })
        payload = {"version": "3.0", "fingerprint": v3["fingerprint"], "approval": "SEAL-THREE"}
        self.assertEqual(contracts.publish(self.conn, payload, "admin")["state"], "published")
        self.assertEqual(contracts.negotiate(self.conn, "3.1")["version"], "3.0")

    def test_minor_cannot_skip_predecessor(self):
        self.reject("unknown_contract", contracts.draft, {"version": "1.3", "fields": seed.BASIC})

    def test_schema_rejects_cross_dimension_unit(self):
        mapping = [
            {**datum, "unit": "degree"} if datum["attribute"] == "light" else datum
            for datum in seed.MOBILE
        ]
        self.reject("bad_unit", contracts.draft, {"version": "3.0", "fields": mapping})
