from datetime import date

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tests.common import freeze_time


@tagged("post_install", "-at_install")
class TestHospitalBudget(TransactionCase):
    """Budget spending, frozen rate and department, exhaustion notification."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cardiology = cls.env["hr.department"].create({"name": "Cardiology"})
        cls.surgery = cls.env["hr.department"].create({"name": "Surgery"})
        cls.employee = cls.env["hr.employee"].create(
            {
                "name": "Nurse Test",
                "department_id": cls.cardiology.id,
                "hospital_hourly_rate": 100.0,
            }
        )
        cls.budget = cls.env["hospital.budget"].create(
            {
                "name": "Cardiology 2026",
                "department_id": cls.cardiology.id,
                "date_from": date(2026, 1, 1),
                "date_to": date(2026, 12, 31),
                "amount": 1000.0,
            }
        )
        cls.surgery_budget = cls.env["hospital.budget"].create(
            {
                "name": "Surgery 2026",
                "department_id": cls.surgery.id,
                "date_from": date(2026, 1, 1),
                "date_to": date(2026, 12, 31),
                "amount": 1000.0,
            }
        )

    def _timesheet(self, hours, day=date(2026, 3, 2), employee=None):
        return self.env["hospital.timesheet"].create(
            {"employee_id": (employee or self.employee).id, "date": day, "hours": hours}
        )

    def _assert_budget_matches_timesheets(self, budget):
        timesheets = self.env["hospital.timesheet"].search([("budget_id", "=", budget.id)])
        self.assertAlmostEqual(budget.spent_amount, sum(timesheets.mapped("cost")))
        self.assertAlmostEqual(budget.remaining_amount, budget.amount - budget.spent_amount)

    # ------------------------------------------------------------------
    # Spending (spec 1, 4)
    # ------------------------------------------------------------------

    def test_timesheet_updates_budget(self):
        timesheet = self._timesheet(8)
        self.assertEqual(timesheet.budget_id, self.budget)
        self.assertEqual(timesheet.cost, 800.0)
        self.assertEqual(self.budget.spent_amount, 800.0)
        self.assertEqual(self.budget.remaining_amount, 200.0)
        self.assertEqual(self.budget.usage_percent, 80.0)
        self.assertEqual(self.budget.timesheet_count, 1)

    def test_correction_and_deletion_keep_budget_exact(self):
        """Old code added the full new cost on correction and ignored deletion."""
        timesheet = self._timesheet(8)
        timesheet.hours = 4
        self.assertEqual(self.budget.spent_amount, 400.0)
        self._timesheet(2, day=date(2026, 3, 3)).unlink()
        self.assertEqual(self.budget.spent_amount, 400.0)
        self._assert_budget_matches_timesheets(self.budget)

    def test_date_correction_moves_timesheet_between_budgets(self):
        timesheet = self._timesheet(2)
        timesheet.date = date(2027, 1, 5)  # outside every budget
        self.assertFalse(timesheet.budget_id)
        self.assertEqual(self.budget.spent_amount, 0.0)

    def test_budget_created_or_moved_later_reassigns_timesheets(self):
        early = self._timesheet(2, day=date(2027, 3, 1))  # no 2027 budget yet
        self.assertFalse(early.budget_id)
        budget_2027 = self.env["hospital.budget"].create(
            {
                "name": "Cardiology 2027",
                "department_id": self.cardiology.id,
                "date_from": date(2027, 1, 1),
                "date_to": date(2027, 12, 31),
                "amount": 1000.0,
            }
        )
        self.assertEqual(early.budget_id, budget_2027)
        self.assertEqual(budget_2027.spent_amount, 200.0)
        budget_2027.date_from = date(2027, 6, 1)  # period no longer covers it
        self.assertFalse(early.budget_id)
        self.assertEqual(budget_2027.spent_amount, 0.0)

    # ------------------------------------------------------------------
    # Rate and department frozen at entry (spec 2, 3)
    # ------------------------------------------------------------------

    def test_rate_change_does_not_recost_old_timesheets(self):
        old = self._timesheet(4)
        # Stored computes are evaluated at flush; every request (form, RPC,
        # turnstile batch) ends with one, so the rate is fixed before any
        # later change of the employee's rate.
        self.env.flush_all()
        self.employee.hospital_hourly_rate = 150.0
        new = self._timesheet(4, day=date(2026, 3, 3))
        self.assertEqual(old.cost, 400.0)
        self.assertEqual(new.cost, 600.0)
        self.assertEqual(self.budget.spent_amount, 1000.0)
        old.hours = 2  # a correction keeps the rate of the entry
        self.assertEqual(old.cost, 200.0)

    def test_transfer_does_not_move_old_timesheets(self):
        old = self._timesheet(4)
        self.employee.department_id = self.surgery
        self.assertEqual(old.budget_id, self.budget)
        self.assertEqual(self.budget.spent_amount, 400.0)
        self.assertEqual(self.surgery_budget.spent_amount, 0.0)

    def test_department_taken_from_version_on_timesheet_date(self):
        """The budget is the one of the department on the timesheet date."""
        self.employee.version_id.date_version = date(2026, 1, 1)
        self.employee.create_version(
            {"date_version": date(2026, 6, 1), "department_id": self.surgery.id}
        )
        before = self._timesheet(1, day=date(2026, 3, 1))
        after = self._timesheet(1, day=date(2026, 7, 1))
        self.assertEqual(before.budget_id, self.budget)
        self.assertEqual(after.budget_id, self.surgery_budget)

    def test_staff_without_hr_rights_creates_own_timesheet(self):
        """Rate and department are computed as superuser (stored computes)."""
        user = new_test_user(self.env, login="nurse_own", groups="base.group_user")
        self.employee.user_id = user
        timesheet = (
            self.env["hospital.timesheet"]
            .with_user(user)
            .create({"date": date(2026, 3, 4), "hours": 3})
        )
        self.assertEqual(timesheet.employee_id, self.employee)
        self.assertEqual(timesheet.sudo().cost, 300.0)
        self.assertEqual(timesheet.sudo().budget_id, self.budget)

    def test_date_defaults_to_today_not_to_server_start(self):
        with freeze_time("2026-03-05"):
            timesheet = self.env["hospital.timesheet"].create(
                {"employee_id": self.employee.id, "hours": 1}
            )
        self.assertEqual(timesheet.date, date(2026, 3, 5))

    def test_display_name(self):
        self.assertEqual(self._timesheet(8).display_name, "Nurse Test / 2026-03-02 / 8h")

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def test_invalid_hours_raise_user_error(self):
        for hours in (0, -5, 25):
            with self.subTest(hours=hours), self.assertRaises(UserError):
                self._timesheet(hours)
        timesheet = self._timesheet(8)
        with self.assertRaises(UserError):
            timesheet.hours = 50

    def test_budget_dates_raise_user_error(self):
        with self.assertRaises(UserError):
            self.env["hospital.budget"].create(
                {
                    "name": "Backwards",
                    "department_id": self.cardiology.id,
                    "date_from": date(2031, 12, 31),
                    "date_to": date(2031, 1, 1),
                    "amount": 1.0,
                }
            )
        with self.assertRaises(UserError):
            self.budget.date_to = date(2025, 1, 1)

    def test_turnstile_event_imported_once(self):
        self.env["hospital.timesheet"].create(
            {
                "employee_id": self.employee.id,
                "date": date(2026, 3, 5),
                "hours": 1,
                "external_id": "T-1",
            }
        )
        with self.assertRaises(UserError):
            self.env["hospital.timesheet"].create(
                {
                    "employee_id": self.employee.id,
                    "date": date(2026, 3, 6),
                    "hours": 1,
                    "external_id": "T-1",
                }
            )

    def test_hourly_rate_cannot_be_negative(self):
        with self.assertRaises(UserError):
            self.employee.hospital_hourly_rate = -100

    def test_timesheet_without_employee_is_a_readable_error(self):
        lonely = new_test_user(self.env, login="no_employee", groups="base.group_user")
        with self.assertRaises(UserError):
            self.env["hospital.timesheet"].with_user(lonely).create(
                {"date": date(2026, 3, 9), "hours": 8}
            )

    def test_budget_amount_cannot_be_negative(self):
        with self.assertRaises(UserError):
            self.env["hospital.budget"].create(
                {
                    "name": "Negative",
                    "department_id": self.cardiology.id,
                    "date_from": date(2031, 1, 1),
                    "date_to": date(2031, 12, 31),
                    "amount": -100.0,
                }
            )
        with self.assertRaises(UserError):
            self.budget.amount = -1

    # ------------------------------------------------------------------
    # Search, sort, group on the computed spending
    # ------------------------------------------------------------------

    def test_overspent_filter_sort_and_group(self):
        self._timesheet(12)  # 1200 of 1000
        Budget = self.env["hospital.budget"]
        self.assertIn(self.budget, Budget.search([("remaining_amount", "<", 0)]))
        self.assertNotIn(self.surgery_budget, Budget.search([("remaining_amount", "<", 0)]))
        self.assertIn(self.budget, Budget.search([("spent_amount", ">", 1000)]))
        ordered = Budget.search(
            [("id", "in", (self.budget | self.surgery_budget).ids)], order="spent_amount desc"
        )
        self.assertEqual(ordered[0], self.budget)
        groups = dict(
            Budget._read_group(
                [("id", "in", (self.budget | self.surgery_budget).ids)],
                ["department_id"],
                ["spent_amount:sum"],
            )
        )
        self.assertEqual(groups[self.cardiology], 1200.0)

    # ------------------------------------------------------------------
    # Exhaustion notification (spec 5)
    # ------------------------------------------------------------------

    def _exhaustion_messages(self):
        return self.budget.message_ids.filtered(lambda m: "Budget exhausted" in (m.body or ""))

    def test_exhaustion_notifies_finance_once(self):
        # postcommit hooks never run in tests (no commit): call the check directly
        self._timesheet(8)
        self.budget._check_exhaustion()
        self.assertFalse(self._exhaustion_messages())

        self._timesheet(3, day=date(2026, 3, 3))  # 1100 of 1000
        self.budget._check_exhaustion()
        messages = self._exhaustion_messages()
        self.assertEqual(len(messages), 1)
        finance = self.env.ref("hospital_budget.group_budget_manager").all_user_ids.partner_id
        self.assertEqual(messages.partner_ids, finance)

        self._timesheet(1, day=date(2026, 3, 4))  # still exhausted: no second message
        self.budget._check_exhaustion()
        self.assertEqual(len(self._exhaustion_messages()), 1)

        self.budget.amount = 2000.0  # room again: flag reset
        self.budget._check_exhaustion()
        self.assertFalse(self.budget.exhausted_notified)
        self.budget.amount = 1000.0  # exhausted again: new message
        self.budget._check_exhaustion()
        self.assertEqual(len(self._exhaustion_messages()), 2)

    def test_empty_budget_with_zero_plan_is_not_reported(self):
        zero = self.env["hospital.budget"].create(
            {
                "name": "Zero plan",
                "department_id": self.surgery.id,
                "date_from": date(2028, 1, 1),
                "date_to": date(2028, 12, 31),
                "amount": 0.0,
            }
        )
        zero._check_exhaustion()
        self.assertFalse(zero.exhausted_notified)

    def test_exhausted_budget_still_accepts_timesheets(self):
        self._timesheet(10)
        timesheet = self._timesheet(5, day=date(2026, 3, 3))  # beyond the plan
        self.assertEqual(timesheet.budget_id, self.budget)
        self.assertEqual(self.budget.remaining_amount, -500.0)

    # ------------------------------------------------------------------
    # Dashboard
    # ------------------------------------------------------------------

    def test_chart_data(self):
        self._timesheet(2, day=date(2026, 4, 1))
        self._timesheet(3, day=date(2026, 4, 2))
        data = self.env["hospital.budget"].get_chart_data(self.budget.id)
        self.assertEqual([p["spent"] for p in data["points"]], [200.0, 500.0])
