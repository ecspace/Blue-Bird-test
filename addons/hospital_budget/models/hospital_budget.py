import logging
import time

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import SQL

_logger = logging.getLogger(__name__)

class HospitalBudget(models.Model):
    """    The spent amount is not stored: it is the sum of the costs of the budget's
    timesheets, computed when the budget is read. It is therefore exact after
    any create, correction or deletion of timesheets, and timesheets never
    write to the budget row, so concurrent timesheets do not block each other
    on it.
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
        # compute_sudo: the totals do not depend on which timesheets the reader
    # may see - a department head sees the full spending of their budget.
    spent_amount = fields.Monetary(
        string="Spent", compute="_compute_spending", compute_sudo=True
    )
    remaining_amount = fields.Monetary(
        string="Remaining",
        compute="_compute_spending",
        compute_sudo=True,
    )
    usage_percent = fields.Float(
        string="Usage (%)", compute="_compute_spending", compute_sudo=True
    )
    timesheet_ids = fields.One2many("hospital.timesheet", "budget_id", string="Timesheets")
    timesheet_count = fields.Integer(compute="_compute_spending", compute_sudo=True)
    last_activity = fields.Datetime(readonly=True, copy=False)

    _date_check = models.Constraint(
        "CHECK(date_from <= date_to)",
        "The start date of a budget must be before its end date.",
    )

    @api.depends("amount", "timesheet_ids.cost")
    def _compute_spending(self):
        """Sum the timesheets of all budgets in self with a single query."""
        totals = {
            budget.id: (spent, count)
            for budget, spent, count in self.env["hospital.timesheet"]._read_group(
                [("budget_id", "in", self._origin.ids)],
                groupby=["budget_id"],
                aggregates=["cost:sum", "__count"],
            )
        }
        for budget in self:
            spent, count = totals.get(budget._origin.id, (0.0, 0))
            budget.spent_amount = spent
            budget.timesheet_count = count
            budget.remaining_amount = budget.amount - spent
            budget.usage_percent = spent / budget.amount * 100 if budget.amount else 0.0

    def _field_to_sql(self, alias, field_expr, query=None):
        """SQL for the computed spending fields, so they can be searched,
        sorted and summed in grouped lists like stored fields.

        Same formula as _compute_spending: the sum of the costs of the
        budget's timesheets. A correlated subquery on the indexed budget_id.
        """
        if field_expr in ("spent_amount", "remaining_amount"):
            self.env["hospital.timesheet"].flush_model(["budget_id", "cost"])
            spent = SQL(
                "(SELECT COALESCE(SUM(t.cost), 0)"
                " FROM hospital_timesheet t WHERE t.budget_id = %s)",
                SQL.identifier(alias, "id"),
            )
            if field_expr == "spent_amount":
                return spent
            return SQL("(%s - %s)", SQL.identifier(alias, "amount"), spent)
        return super()._field_to_sql(alias, field_expr, query)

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
