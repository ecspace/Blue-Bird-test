from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tests.common import JsonRpcException
from odoo.tools import mute_logger

ROUTE = "/hospital/api/timesheets"


@tagged("post_install", "-at_install")
class TestTurnstileImport(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        department = cls.env["hr.department"].create({"name": "Emergency"})
        cls.employee = cls.env["hr.employee"].create(
            {
                "name": "Night Nurse",
                "department_id": department.id,
                "hospital_hourly_rate": 100.0,
                "barcode": "0042",
            }
        )
        cls.budget = cls.env["hospital.budget"].create(
            {
                "name": "Emergency 2026",
                "department_id": department.id,
                "date_from": "2026-01-01",
                "date_to": "2026-12-31",
                "amount": 100000.0,
            }
        )
        cls.turnstile_user = new_test_user(
            cls.env,
            login="turnstile",
            groups="base.group_user,hospital_budget.group_turnstile",
        )
        new_test_user(cls.env, login="plain_nurse", groups="base.group_user")

    def _post(self, login, entries):
        self.authenticate(login, login)
        return self.make_jsonrpc_request(ROUTE, {"entries": entries})

    def _entry(self, event_id, badge="0042", hours=8, day="2026-05-04"):
        return {"event_id": event_id, "badge": badge, "date": day, "hours": hours}

    def _timesheets(self, event_ids):
        return self.env["hospital.timesheet"].search([("external_id", "in", event_ids)])

    def test_resent_batch_is_skipped_not_failed(self):
        batch = [self._entry("E-1"), self._entry("E-2", day="2026-05-05")]
        self.assertEqual(
            self._post("turnstile", batch),
            {"created": 2, "skipped": 0, "failed": 0, "errors": []},
        )
        self.assertEqual(
            self._post("turnstile", batch),
            {"created": 0, "skipped": 2, "failed": 0, "errors": []},
        )
        timesheets = self._timesheets(["E-1", "E-2"])
        self.assertEqual(len(timesheets), 2)
        self.assertEqual(timesheets.budget_id, self.budget)
        self.assertEqual(self.budget.spent_amount, 1600.0)

    def test_event_twice_in_one_batch_is_imported_once(self):
        result = self._post("turnstile", [self._entry("E-3"), self._entry("E-3")])
        self.assertEqual((result["created"], result["skipped"]), (1, 1))
        self.assertEqual(len(self._timesheets(["E-3"])), 1)

    @mute_logger("odoo.addons.hospital_budget.controllers.turnstile")
    def test_invalid_entries_are_reported_and_do_not_reject_the_batch(self):
        result = self._post(
            "turnstile",
            [
                self._entry("E-4"),
                self._entry("E-5", badge="NO-SUCH-BADGE"),
                self._entry("E-6", hours=30),
                {"event_id": "E-7", "badge": "0042"},  # no date, no hours
            ],
        )
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["failed"], 3)
        self.assertEqual([e["event_id"] for e in result["errors"]], ["E-7", "E-5", "E-6"])
        self.assertEqual(
            self._timesheets(["E-4", "E-5", "E-6", "E-7"]).mapped("external_id"), ["E-4"]
        )

    @mute_logger("odoo.addons.hospital_budget.controllers.turnstile")
    def test_malformed_entries_do_not_reject_the_batch(self):
        result = self._post(
            "turnstile",
            [
                self._entry("M-1"),
                self._entry("M-2", hours=None),
                self._entry("M-3", hours="8"),
                self._entry("M-4", day="2026-13-45"),
                {**self._entry("M-5"), "date": 20260501},
                self._entry(""),
            ],
        )
        self.assertEqual(result["created"], 1)
        self.assertEqual(
            [error["error"] for error in result["errors"]],
            [
                "hours must be a number",
                "hours must be a number",
                "date must be a string YYYY-MM-DD",
                "date must be a string YYYY-MM-DD",
                "event_id is empty",
            ],
        )

    def test_missing_entries_is_a_readable_error(self):
        self.authenticate("turnstile", "turnstile")
        with self.assertRaises(JsonRpcException) as error:
            self.make_jsonrpc_request(ROUTE, {})
        self.assertIn("UserError", str(error.exception))

    def test_plain_user_cannot_import(self):
        with self.assertRaises(JsonRpcException) as error:
            self._post("plain_nurse", [self._entry("E-8")])
        self.assertIn("AccessError", str(error.exception))
        self.assertFalse(self._timesheets(["E-8"]))
