import logging
import time

from psycopg2 import errors

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.fields import Domain
from odoo.tools import SQL, format_amount

_logger = logging.getLogger(__name__)

# key of the pending exhaustion check in cr.postcommit.data
EXHAUSTION_CHECK_KEY = "hospital_budget.exhaustion_check"


class HospitalBudget(models.Model):
    """Payroll budget of a hospital department for a period.

    The spent amount is not stored: it is the sum of the costs of the budget's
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
        string="Spent",
        compute="_compute_spending",
        compute_sudo=True,
        search="_search_spent_amount",
    )
    remaining_amount = fields.Monetary(
        string="Remaining",
        compute="_compute_spending",
        compute_sudo=True,
        search="_search_remaining_amount",
    )
    usage_percent = fields.Float(string="Usage (%)", compute="_compute_spending", compute_sudo=True)
    timesheet_ids = fields.One2many("hospital.timesheet", "budget_id", string="Timesheets")
    timesheet_count = fields.Integer(compute="_compute_spending", compute_sudo=True)
    last_activity = fields.Datetime(readonly=True, copy=False)
    exhausted_notified = fields.Boolean(
        readonly=True,
        copy=False,
        help="Finance has been notified that the budget is exhausted. Reset when "
        "the budget has room again, so the next exhaustion is notified again.",
    )

    _amount_positive = models.Constraint(
        "CHECK(amount >= 0)",
        "The planned amount of a budget cannot be negative.",
    )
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

    def _search_spent_amount(self, operator, value):
        return self._search_spending("spent_amount", operator, value)

    def _search_remaining_amount(self, operator, value):
        return self._search_spending("remaining_amount", operator, value)

    def _search_spending(self, field_expr, operator, value):
        """Domain on a spending field, built from the SQL of _field_to_sql.

        A search method is required anyway: views only accept filters on
        fields that are stored or have one (the "Overspent" filter).
        """
        if operator not in ("<", "<=", ">", ">="):
            return NotImplemented
        return Domain.custom(
            to_sql=lambda model, alias, query: SQL(
                "%s %s %s",
                model._field_to_sql(alias, field_expr, query),
                SQL(operator),
                value,
            )
        )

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
            raise ValidationError(_("The start date of a budget must be before its end date."))

    @api.model
    def _check_amount(self, amount):
        """Same reason as _check_hours_value: readable error before the DB CHECK."""
        if amount is not None and amount < 0:
            raise ValidationError(_("The planned amount of a budget cannot be negative."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_dates_order(vals.get("date_from"), vals.get("date_to"))
            self._check_amount(vals.get("amount"))
        budgets = super().create(vals_list)
        budgets._reassign_timesheets()
        return budgets

    def write(self, vals):
        if "amount" in vals:
            self._check_amount(vals["amount"])
        if "date_from" in vals or "date_to" in vals:
            for budget in self:
                self._check_dates_order(
                    vals.get("date_from", budget.date_from),
                    vals.get("date_to", budget.date_to),
                )
        res = super().write(vals)
        if {"department_id", "date_from", "date_to"} & vals.keys():
            self._reassign_timesheets()
        if "amount" in vals:
            self._schedule_exhaustion_check()
        return res

    def _reassign_timesheets(self):
        """Re-attach timesheets when a budget appears or its department or period changes.

        A timesheet's budget_id depends on its own department and date only,
        so creating a budget later, or moving its period, would otherwise
        leave timesheets without budget or attached to a budget whose period
        no longer covers them.
        """
        domain = Domain("budget_id", "in", self.ids)
        for budget in self:
            domain |= Domain(
                [
                    ("budget_id", "=", False),
                    ("department_id", "=", budget.department_id.id),
                    ("date", ">=", budget.date_from),
                    ("date", "<=", budget.date_to),
                ]
            )
        Timesheet = self.env["hospital.timesheet"]
        timesheets = Timesheet.search(domain)
        budgets_before = timesheets.budget_id
        # modified() first, while the cache still holds the old budget, so the
        # spending of the budgets the timesheets leave is invalidated; then
        # mark budget_id for recomputation (the new budget is invalidated
        # when the new value is assigned)
        timesheets.modified(["budget_id"])
        self.env.add_to_compute(Timesheet._fields["budget_id"], timesheets)
        Timesheet._notify_budgets(self | budgets_before | timesheets.budget_id)

    # ------------------------------------------------------------------
    # Exhaustion notification (spec 5)
    # ------------------------------------------------------------------

    def _schedule_exhaustion_check(self):
        """Check these budgets for exhaustion once the transaction is committed.

        The check has to see the committed timesheets of concurrent
        transactions too: two transactions that together bring a budget to
        100% would each see only their own timesheet, and neither would
        notice. After commit, in a new transaction, the last one sees both.
        All budgets touched by the transaction are checked in one go.
        """
        if not self:
            return
        data = self.env.cr.postcommit.data
        if EXHAUSTION_CHECK_KEY not in data:
            data[EXHAUSTION_CHECK_KEY] = set()
            registry = self.env.registry

            @self.env.cr.postcommit.add
            def check_exhaustion():
                budget_ids = data.pop(EXHAUSTION_CHECK_KEY)
                with registry.cursor() as cr:
                    env = api.Environment(cr, SUPERUSER_ID, {})
                    env["hospital.budget"].browse(budget_ids)._check_exhaustion()

        data[EXHAUSTION_CHECK_KEY].update(self.ids)

    def _check_exhaustion(self):
        """Record the exhaustion state of the budgets and notify finance once.

        A single UPDATE computes the spending, compares it with the plan and
        flips exhausted_notified only when the state changed, so when several
        checks run at the same time only the one that flipped the flag
        notifies. A check that collides with a concurrent one on the same row
        gets a serialization failure: the other check handles that budget.
        """
        if not self.ids:
            return
        self.flush_model(["amount", "exhausted_notified"])
        self.env["hospital.timesheet"].flush_model(["budget_id", "cost"])
        try:
            with self.env.cr.savepoint(flush=False):
                self.env.cr.execute(
                    SQL(
                        """
                        UPDATE hospital_budget b
                           SET exhausted_notified = s.spent > 0 AND s.spent >= b.amount
                          FROM (SELECT b2.id, COALESCE(SUM(t.cost), 0) AS spent
                                  FROM hospital_budget b2
                             LEFT JOIN hospital_timesheet t ON t.budget_id = b2.id
                                 WHERE b2.id IN %s
                              GROUP BY b2.id) s
                         WHERE b.id = s.id
                           AND b.exhausted_notified
                               IS DISTINCT FROM (s.spent > 0 AND s.spent >= b.amount)
                     RETURNING b.id, b.exhausted_notified
                        """,
                        tuple(self.ids),
                    ),
                    # a collision with a concurrent check is expected and
                    # handled below: do not log it as an error
                    log_exceptions=False,
                )
                changed = self.env.cr.fetchall()
        except errors.SerializationFailure:
            _logger.info("Exhaustion of budgets %s is being checked concurrently", self.ids)
            return
        self.invalidate_recordset(["exhausted_notified"])
        self.browse(
            [budget_id for budget_id, exhausted in changed if exhausted]
        )._notify_exhausted()

    def _notify_exhausted(self):
        finance = self.env.ref("hospital_budget.group_budget_manager").all_user_ids.partner_id
        for budget in self:
            budget.message_post(
                body=_(
                    "Budget exhausted: %(spent)s spent of %(amount)s planned.",
                    spent=format_amount(self.env, budget.spent_amount, budget.currency_id),
                    amount=format_amount(self.env, budget.amount, budget.currency_id),
                ),
                partner_ids=finance.ids,
                subtype_xmlid="mail.mt_comment",
            )

    @api.model
    def _cron_check_exhaustion(self):
        """Safety net: a check lost between commit and postcommit (crash or
        restart of the server) is caught by the next run."""
        self.search([])._check_exhaustion()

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
        """Return the cumulative spending per day of a budget for the dashboard.

        Runs with the access rights of the caller: a budget the user may not
        read (staff, the head of another department) raises AccessError.
        """
        budget = self.browse(int(budget_id))
        budget.check_access("read")
        daily = self.env["hospital.timesheet"]._read_group(
            [("budget_id", "=", budget.id)],
            groupby=["date:day"],
            aggregates=["cost:sum"],
            order="date:day",
        )
        cumulative = 0.0
        points = []
        for day, cost in daily:
            cumulative += cost
            points.append({"date": str(day), "spent": cumulative})

        return {
            "name": budget.name,
            "amount": budget.amount,
            "spent": budget.spent_amount,
            "currency": budget.currency_id.symbol,
            "points": points,
        }
