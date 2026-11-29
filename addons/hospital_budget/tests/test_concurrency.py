import random
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date
from unittest.mock import patch

from odoo import api
from odoo.modules.registry import DummyRLock, Registry
from odoo.tests.common import BaseCase, get_db_name, tagged


@tagged("post_install", "-at_install")
class TestConcurrentTimesheets(BaseCase):
    """Two workers write timesheets of the same budget at the same time.

    Uses real, separately committed transactions (like two HTTP workers),
    so the test data is committed and removed again in cleanUpClass.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.registry = Registry(get_db_name())
        cls.addClassCleanup(cls.cleanUpClass)
        suffix = random.randint(100000, 999999)
        with cls.registry.cursor() as cr:
            env = api.Environment(cr, api.SUPERUSER_ID, {})
            department = env["hr.department"].create({"name": f"Concurrency {suffix}"})
            employees = env["hr.employee"].create(
                [
                    {
                        "name": f"Worker {suffix} {index}",
                        "department_id": department.id,
                        "hospital_hourly_rate": 100.0,
                    }
                    for index in range(2)
                ]
            )
            budget = env["hospital.budget"].create(
                {
                    "name": f"Concurrency {suffix}",
                    "department_id": department.id,
                    "date_from": date(2026, 1, 1),
                    "date_to": date(2026, 12, 31),
                    "amount": 1_000_000.0,
                }
            )
            cls.department_id = department.id
            cls.employee_ids = employees.ids
            cls.budget_id = budget.id

    @classmethod
    def cleanUpClass(cls):
        with cls.registry.cursor() as cr:
            env = api.Environment(cr, api.SUPERUSER_ID, {})
            env["hospital.timesheet"].search([("budget_id", "=", cls.budget_id)]).unlink()
            env["hospital.budget"].browse(cls.budget_id).unlink()
            env["hr.employee"].browse(cls.employee_ids).unlink()
            env["hr.department"].browse(cls.department_id).unlink()

    def setUp(self):
        super().setUp()
        # Post-install tests run while the main thread holds Registry._lock
        # (the registry is still being loaded), so any other thread creating
        # an Environment would wait for it forever. Odoo's own test mode
        # replaces the lock with a DummyRLock for the same reason
        # (odoo/tests/common.py); unlike test mode, cursors stay real here.
        patcher = patch.object(Registry, "_lock", DummyRLock())
        patcher.start()
        self.addCleanup(patcher.stop)

    def _create_timesheet(self, cr, employee_id):
        env = api.Environment(cr, api.SUPERUSER_ID, {})
        env["hospital.timesheet"].create(
            {"employee_id": employee_id, "date": date(2026, 2, 2), "hours": 1}
        )
        env.flush_all()

    def test_second_worker_is_not_blocked_by_the_first(self):
        """While worker A's transaction is still open, worker B creates a
        timesheet in the same budget and commits.

        Old code: every timesheet updated the budget row, so B waited for A's
        row lock and, once A committed, failed with a serialization error
        (made worse by the in-transaction retry: InFailedSqlTransaction).
        """
        first, second = self.employee_ids

        def worker_b():
            with self.registry.cursor() as cr:
                cr.execute("SET LOCAL lock_timeout = '20s'")
                self._create_timesheet(cr, second)

        with ThreadPoolExecutor(max_workers=1) as executor:
            with self.registry.cursor() as cr_a:
                self._create_timesheet(cr_a, first)  # A: not committed yet
                future_b = executor.submit(worker_b)
                done, _pending = wait([future_b], timeout=5)
                b_finished_while_a_open = future_b in done
            # A commits on leaving the block; on old code B is unblocked only now
            future_b.result(timeout=30)  # re-raises B's error, if any

        self.assertTrue(
            b_finished_while_a_open,
            "Worker B waited for worker A: timesheets compete for the budget row",
        )
        with self.registry.cursor() as cr:
            env = api.Environment(cr, api.SUPERUSER_ID, {})
            budget = env["hospital.budget"].browse(self.budget_id)
            timesheets = env["hospital.timesheet"].search([("budget_id", "=", self.budget_id)])
            self.assertEqual(len(timesheets), 2)
            self.assertEqual(budget.spent_amount, sum(timesheets.mapped("cost")))
