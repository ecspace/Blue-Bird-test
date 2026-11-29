from datetime import date

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestAccess(TransactionCase):
    """Who sees what (spec 8): staff, department head, finance."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.nurse = new_test_user(cls.env, login="acc_nurse", groups="base.group_user")
        cls.head = new_test_user(
            cls.env, login="acc_head", groups="hospital_budget.group_budget_head"
        )
        cls.finance = new_test_user(
            cls.env, login="acc_finance", groups="hospital_budget.group_budget_manager"
        )
        cls.ward = cls.env["hr.department"].create({"name": "Ward"})
        cls.other = cls.env["hr.department"].create({"name": "Other ward"})
        Employee = cls.env["hr.employee"]
        head_employee = Employee.create(
            {
                "name": "Head",
                "department_id": cls.ward.id,
                "user_id": cls.head.id,
                "hospital_hourly_rate": 300,
            }
        )
        cls.ward.manager_id = head_employee
        cls.nurse_employee = Employee.create(
            {
                "name": "Nurse",
                "department_id": cls.ward.id,
                "user_id": cls.nurse.id,
                "hospital_hourly_rate": 100,
            }
        )
        cls.colleague = Employee.create(
            {"name": "Colleague", "department_id": cls.ward.id, "hospital_hourly_rate": 150}
        )
        cls.stranger = Employee.create(
            {"name": "Stranger", "department_id": cls.other.id, "hospital_hourly_rate": 999}
        )
        Budget = cls.env["hospital.budget"]
        period = {"date_from": date(2026, 1, 1), "date_to": date(2026, 12, 31), "amount": 10000}
        cls.ward_budget = Budget.create(
            {"name": "Ward 2026", "department_id": cls.ward.id, **period}
        )
        cls.other_budget = Budget.create(
            {"name": "Other 2026", "department_id": cls.other.id, **period}
        )
        Timesheet = cls.env["hospital.timesheet"]
        cls.own_ts, cls.colleague_ts, cls.stranger_ts = Timesheet.create(
            [
                {"employee_id": employee.id, "date": date(2026, 4, 1), "hours": 1}
                for employee in (cls.nurse_employee, cls.colleague, cls.stranger)
            ]
        )

    def _timesheets(self, user):
        return self.env["hospital.timesheet"].with_user(user)

    def _budgets(self, user):
        return self.env["hospital.budget"].with_user(user)

    # ------------------------------------------------------------------
    # Staff
    # ------------------------------------------------------------------

    def test_staff_sees_only_own_timesheets(self):
        self.assertEqual(self._timesheets(self.nurse).search([]), self.own_ts)

    def test_staff_does_not_see_budgets(self):
        with self.assertRaises(AccessError):
            self._budgets(self.nurse).search([])
        with self.assertRaises(AccessError):
            self._budgets(self.nurse).get_chart_data(self.ward_budget.id)

    def test_staff_manages_own_timesheets_only(self):
        Timesheet = self._timesheets(self.nurse)
        own = Timesheet.create({"date": date(2026, 4, 2), "hours": 2})
        own.hours = 3
        own.unlink()
        with self.assertRaises(AccessError):
            Timesheet.create(
                {"employee_id": self.colleague.id, "date": date(2026, 4, 3), "hours": 1}
            )
        with self.assertRaises(AccessError):
            self.colleague_ts.with_user(self.nurse).note = "not mine"
        with self.assertRaises(AccessError):
            self.colleague_ts.with_user(self.nurse).unlink()

    def test_staff_cannot_hand_a_timesheet_to_someone_else(self):
        with self.assertRaises(AccessError):
            self.own_ts.with_user(self.nurse).employee_id = self.colleague

    # ------------------------------------------------------------------
    # Department head
    # ------------------------------------------------------------------

    def test_head_sees_own_department_only(self):
        self.assertEqual(self._timesheets(self.head).search([]), self.own_ts | self.colleague_ts)
        self.assertEqual(self._budgets(self.head).search([]), self.ward_budget)
        data = self._budgets(self.head).get_chart_data(self.ward_budget.id)
        self.assertEqual(data["spent"], 250.0)
        with self.assertRaises(AccessError):
            self._budgets(self.head).get_chart_data(self.other_budget.id)

    def test_head_cannot_change_budgets_or_other_departments(self):
        with self.assertRaises(AccessError):
            self.ward_budget.with_user(self.head).amount = 1
        with self.assertRaises(AccessError):
            self._timesheets(self.head).create(
                {"employee_id": self.stranger.id, "date": date(2026, 4, 3), "hours": 1}
            )
        with self.assertRaises(AccessError):
            self.colleague_ts.with_user(self.head).employee_id = self.stranger

    # ------------------------------------------------------------------
    # Finance
    # ------------------------------------------------------------------

    def test_finance_sees_everything(self):
        self.assertEqual(
            self._timesheets(self.finance).search(
                [("id", "in", (self.own_ts | self.colleague_ts | self.stranger_ts).ids)]
            ),
            self.own_ts | self.colleague_ts | self.stranger_ts,
        )
        data = self._budgets(self.finance).get_chart_data(self.other_budget.id)
        self.assertEqual(data["spent"], 999.0)
        self.ward_budget.with_user(self.finance).amount = 20000

    def test_chart_data_rejects_non_integer_id(self):
        with self.assertRaises(ValueError):
            self._budgets(self.finance).get_chart_data("0 OR 1=1")
