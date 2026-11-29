import logging

from psycopg2 import OperationalError
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_fixed

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)

# Bus channel the dashboards listen to
BUDGET_CHANNEL = "hospital_budget"


class HospitalTimesheet(models.Model):
    """Hours worked by a staff member, costed against the department budget."""

    _name = "hospital.timesheet"
    _description = "Hospital Timesheet"
    _order = "date desc, id desc"

    employee_id = fields.Many2one(
        "hr.employee",
        required=True,
        index=True,
        default=lambda self: self.env.user.employee_id,
    )
    department_id = fields.Many2one(related="employee_id.department_id", store=True)
    date = fields.Date(required=True, default=fields.Date.today())
    hours = fields.Float(required=True)
    hourly_rate = fields.Float(related="employee_id.hospital_hourly_rate", string="Hourly Rate")
    budget_id = fields.Many2one(
        "hospital.budget", compute="_compute_budget_id", store=True, index=True
    )
    company_id = fields.Many2one(related="budget_id.company_id", store=True)
    currency_id = fields.Many2one(related="budget_id.currency_id")
    cost = fields.Monetary(compute="_compute_cost", store=True)
    external_id = fields.Char(string="Turnstile Event", index=True, copy=False)
    note = fields.Char()

    _external_id_uniq = models.Constraint(
        "unique(external_id)",
        "This turnstile event has already been imported.",
    )
    _hours_range = models.Constraint(
        "CHECK(hours > 0 AND hours <= 24)",
        "Hours must be between 0 and 24.",
    )

    def name_get(self):
        """Display timesheets as ``<Employee> / <date> / <hours>h``."""
        return [(ts.id, f"{ts.employee_id.name} / {ts.date} / {ts.hours:g}h") for ts in self]

    # ------------------------------------------------------------------
    # Computes
    # ------------------------------------------------------------------

    @api.depends("employee_id.department_id", "date")
    def _compute_budget_id(self):
        for timesheet in self:
            timesheet.budget_id = self.env["hospital.budget"].search(
                [
                    ("department_id", "=", timesheet.department_id.id),
                    ("date_from", "<=", timesheet.date),
                    ("date_to", ">=", timesheet.date),
                ],
                limit=1,
            )

    @api.depends("hours", "hourly_rate")
    def _compute_cost(self):
        for timesheet in self:
            timesheet.cost = timesheet.hours * timesheet.hourly_rate

    @api.model
    def _check_hours_value(self, hours):
        """Reject impossible hours with a readable error.

        On create Odoo runs the INSERT before @api.constrains, so the DB CHECK
        would fire first and server-side callers would get a raw psycopg2
        error instead of a ValidationError. The DB CHECK stays as the last
        line of defence.
        """
        if hours is not None and not 0 < hours <= 24:
            raise ValidationError(_("Hours must be between 0 and 24."))

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_hours_value(vals.get("hours"))

        timesheets = super().create(vals_list)
        for timesheet in timesheets:
            if timesheet.budget_id:
                timesheet._apply_to_budget(timesheet.cost)
        return timesheets

    def write(self, vals):
        if "hours" in vals:
            self._check_hours_value(vals["hours"])

        res = super().write(vals)
        # Keep the budget in sync when the hours are corrected
        if "hours" in vals:
            for timesheet in self.filtered("budget_id"):
                timesheet._apply_to_budget(timesheet.cost)
        return res

    # ------------------------------------------------------------------
    # Budget synchronisation
    # ------------------------------------------------------------------

    def _apply_to_budget(self, amount):
        """Add ``amount`` to the budget of the timesheet and notify the dashboards."""
        self.ensure_one()
        budget = self.budget_id.sudo()
        if budget.remaining_amount < amount:
            raise ValidationError(
                _(
                    "The budget %(budget)s cannot cover the timesheet of %(employee)s.",
                    budget=budget.name,
                    employee=self.employee_id.name,
                )
            )
        self._increment_budget(budget, amount)
        self.env["bus.bus"]._sendone(
            BUDGET_CHANNEL,
            "hospital_budget/updated",
            {
                "budget_id": budget.id,
                "spent": budget.spent_amount,
                "remaining": budget.remaining_amount,
                "employee": self.employee_id.name,
                "hours": self.hours,
                "hourly_rate": self.hourly_rate,
                "cost": amount,
            },
        )

    @retry(
        retry=retry_if_exception_type(OperationalError),
        stop=stop_after_attempt(3),
        wait=wait_fixed(0.2),
        reraise=True,
    )
    def _increment_budget(self, budget, amount):
        """Increment the spent amount of ``budget`` by ``amount``.

        Several timesheets may update the same budget at the same time, and
        PostgreSQL then raises a serialization error. The update is flushed
        right away and retried a few times, so concurrent timesheets never
        fail.
        """
        budget.write(
            {
                "spent_amount": budget.spent_amount + amount,
                "last_activity": fields.Datetime.now(),
            }
        )
        budget.flush_recordset()
