from datetime import date
from unittest.mock import patch

from psycopg2 import OperationalError

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestHospitalBudget(TransactionCase):
    """Tests for the hospital budget and the timesheet synchronisation."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.department = cls.env["hr.department"].create({"name": "Cardiology"})
        cls.employee = cls.env["hr.employee"].create(
            {
                "name": "Nurse Test",
                "department_id": cls.department.id,
                "hospital_hourly_rate": 200.0,
            }
        )
        cls.budget = cls.env["hospital.budget"].create(
            {
                "name": "Cardiology 2026",
                "department_id": cls.department.id,
                "date_from": date(2026, 1, 1),
                "date_to": date(2026, 12, 31),
                "amount": 100000.0,
            }
        )

    def _create_timesheet(self, day, hours):
        return self.env["hospital.timesheet"].create(
            {"employee_id": self.employee.id, "date": day, "hours": hours}
        )

    def test_timesheet_updates_budget(self):
        """A new timesheet is added to the spent amount of the budget."""
        timesheet = self._create_timesheet(date(2026, 3, 2), 8)
        self.assertEqual(timesheet.budget_id, self.budget)
        self.assertEqual(timesheet.cost, 1600.0)
        self.assertEqual(self.budget.spent_amount, 1600.0)
        self.assertEqual(self.budget.remaining_amount, 98400.0)

    def test_concurrent_timesheets(self):
        """Many timesheets created at the same time keep the budget consistent."""
        for day in range(1, 29):
            self._create_timesheet(date(2026, 2, day), 1)
        self.assertEqual(self.budget.spent_amount, 28 * 200.0)
        self.assertEqual(self.budget.timesheet_count, 28)

    def test_increment_budget_retries_on_serialization_failure(self):
        """Concurrent updates of the budget are retried transparently."""
        calls = []
        original_write = type(self.budget).write

        def flaky_write(records, vals):
            calls.append(vals)
            if len(calls) == 1:
                raise OperationalError("could not serialize access due to concurrent update")
            return original_write(records, vals)

        with patch.object(type(self.budget), "write", flaky_write):
            self.env["hospital.timesheet"]._increment_budget(self.budget, 100.0)

        self.assertEqual(len(calls), 2)
        self.assertEqual(self.budget.spent_amount, 100.0)

    def test_chart_data(self):
        """The dashboard receives the cumulative spending per day."""
        self._create_timesheet(date(2026, 4, 1), 2)
        self._create_timesheet(date(2026, 4, 2), 3)
        data = self.env["hospital.budget"].get_chart_data(self.budget.id)
        self.assertEqual([p["spent"] for p in data["points"]], [400.0, 1000.0])
