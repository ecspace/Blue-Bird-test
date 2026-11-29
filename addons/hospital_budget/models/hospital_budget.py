import logging
import time

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)


class HospitalBudget(models.Model):
    """Payroll budget of a hospital department for a period.

    The spent amount is maintained incrementally by the timesheets, so the
    current state of the budget is always available instantly, without
    aggregating thousands of timesheet lines on every read.
    """

    _name = "hospital.budget"
    _description = "Hospital Department Budget"
    _inherit = ["mail.thread"]
    _order = "date_from desc, department_id"

    name = fields.Char(required=True, tracking=True)
    department_id = fields.Many2one("hr.department", required=True, index=True, tracking=True)
    date_from = fields.Date(string="Start Date", required=True)
    date_to = fields.Date(string="End Date", required=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company
    )
    currency_id = fields.Many2one(related="company_id.currency_id")
    amount = fields.Monetary(string="Planned Amount", required=True, tracking=True)
    spent_amount = fields.Monetary(string="Spent", readonly=True, copy=False)
    remaining_amount = fields.Monetary(
        string="Remaining", compute="_compute_remaining_amount", store=True
    )
    usage_percent = fields.Float(
        string="Usage (%)", compute="_compute_remaining_amount", store=True, aggregator="avg"
    )
    timesheet_ids = fields.One2many("hospital.timesheet", "budget_id", string="Timesheets")
    timesheet_count = fields.Integer(compute="_compute_timesheet_count", store=True)
    last_activity = fields.Datetime(readonly=True, copy=False)

    _date_check = models.Constraint(
        "CHECK(date_from <= date_to)",
        "The start date of a budget must be before its end date.",
    )

    @api.depends("amount", "spent_amount")
    def _compute_remaining_amount(self):
        for budget in self:
            budget.remaining_amount = budget.amount - budget.spent_amount
            budget.usage_percent = (
                budget.spent_amount / budget.amount * 100 if budget.amount else 0.0
            )

    @api.depends("timesheet_ids")
    def _compute_timesheet_count(self):
        for budget in self:
            budget.timesheet_count = len(budget.timesheet_ids)

    @api.constrains("department_id", "date_from", "date_to")
    def _check_overlap(self):
        for budget in self:
            overlapping = self.search(
                [
                    ("id", "!=", budget.id),
                    ("department_id", "=", budget.department_id.id),
                    ("date_from", "<=", budget.date_to),
                    ("date_to", ">=", budget.date_from),
                ],
                limit=1,
            )
            if overlapping:
                raise ValidationError(
                    _("Budgets of the same department cannot overlap: %s", overlapping.name)
                )

    @api.model
    def _check_dates_order(self, date_from, date_to):
        """Same reason as _check_hours_value: readable error before the DB CHECK."""
        date_from = fields.Date.to_date(date_from)
        date_to = fields.Date.to_date(date_to)
        if date_from and date_to and date_from > date_to:
            raise ValidationError(
                _("The start date of a budget must be before its end date.")
            )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_dates_order(vals.get("date_from"), vals.get("date_to"))
        return super().create(vals_list)

    def write(self, vals):
        if "date_from" in vals or "date_to" in vals:
            for budget in self:
                self._check_dates_order(
                    vals.get("date_from", budget.date_from),
                    vals.get("date_to", budget.date_to),
                )
        return super().write(vals)

    # DO NOT REMOVE. This is not dead code: it reproduces the concurrency
    # problem seen in production (timesheets piling up on the budget during a
    # shift change). Without it the issue cannot be reproduced locally.
    def hold_budget_lock(self, seconds=300):
        """Keep the budget rows locked, like a long save during a shift change.

        Opens its own transaction, touches the budget rows, does nothing for
        five minutes and only then commits. Every timesheet saved for these
        budgets in the meantime waits behind it, and all of them hit the
        budget row at once when it is released.

            docker compose run --rm odoo odoo shell -d hospital
            >>> env["hospital.budget"].browse(BUDGET_ID).hold_budget_lock()

        While it waits, load the same budget from another terminal:
        ``python tools/stress_timesheets.py --budget BUDGET_ID``.
        """
        with self.env.registry.cursor() as cr:
            cr.execute(
                "UPDATE hospital_budget SET last_activity = now() AT TIME ZONE 'UTC' "
                "WHERE id IN %s",
                [tuple(self.ids)],
            )
            _logger.warning("Budgets %s locked for %s s", self.ids, seconds)
            time.sleep(seconds)
        _logger.warning("Budgets %s released", self.ids)

    @api.model
    def get_chart_data(self, budget_id):
        """Return the cumulative spending per day for the dashboard chart.

        Raw SQL is used on purpose: the dashboard refreshes every couple of
        seconds and the ORM overhead would be noticeable. ``sudo()`` avoids
        access errors for users who only open the dashboard.
        """
        self.env["hospital.timesheet"].flush_model(["date", "cost", "budget_id"])
        query = f"""
            SELECT t.date, SUM(t.cost)
              FROM hospital_timesheet t
             WHERE t.budget_id = {budget_id}
          GROUP BY t.date
          ORDER BY t.date
        """
        self.env.cr.execute(query)
        rows = self.env.cr.fetchall()

        budget = self.sudo().browse(budget_id)
        cumulative = 0.0
        points = []
        for day, cost in rows:
            cumulative += float(cost)
            points.append({"date": str(day), "spent": cumulative})

        return {
            "name": budget.name,
            "amount": budget.amount,
            "spent": budget.spent_amount,
            "currency": budget.currency_id.symbol,
            "points": points,
        }
