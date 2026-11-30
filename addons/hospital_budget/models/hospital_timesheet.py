from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

# Bus notification the dashboards listen to
BUDGET_UPDATED = "hospital_budget/updated"

# Computed from the employee, the date and the hours. The web client never
# sends them (they are readonly), but RPC could: a direct write would let
# anyone set their own rate or cost.
COMPUTED_FIELDS = {"hourly_rate", "department_id", "budget_id", "company_id", "cost"}


class HospitalTimesheet(models.Model):
    """Hours worked by a staff member, costed against the department budget.

    The cost, the department and therefore the budget are fixed when the
    timesheet is entered. The timesheet never writes to its budget: the budget
    sums its timesheets when it is read (see hospital.budget._compute_spending),
    so concurrent timesheets do not compete for the budget row.
    """

    _name = "hospital.timesheet"
    _description = "Hospital Timesheet"
    _order = "date desc, id desc"

    employee_id = fields.Many2one(
        "hr.employee",
        required=True,
        index=True,
        default=lambda self: self.env.user.employee_id,
    )
    department_id = fields.Many2one(
        "hr.department",
        compute="_compute_department_id",
        store=True,
        index=True,
    )
    # context_today, not today(): a call here would be evaluated once, when the
    # server starts, and every new timesheet would get that same date
    date = fields.Date(required=True, default=fields.Date.context_today)
    hours = fields.Float(required=True)
    hourly_rate = fields.Float(string="Hourly Rate", compute="_compute_hourly_rate", store=True)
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

    @api.depends("employee_id", "date", "hours")
    def _compute_display_name(self):
        """Display timesheets as ``<Employee> / <date> / <hours>h``.

        Odoo 17+ no longer calls name_get(); display_name is the API.
        """
        for timesheet in self:
            timesheet.display_name = (
                f"{timesheet.employee_id.name} / {timesheet.date} / {timesheet.hours:g}h"
            )

    # ------------------------------------------------------------------
    # Computes
    # ------------------------------------------------------------------
    # Stored computed fields are computed as superuser (compute_sudo defaults
    # to store), so staff without HR rights can create their own timesheets
    # even though they cannot read rates or employee versions.

    @api.depends("employee_id")
    def _compute_hourly_rate(self):
        """Rate in force when the timesheet is entered (spec 2).

        Depends on employee_id only, NOT on employee_id.hospital_hourly_rate:
        a later rate change must not re-cost old timesheets. Correcting the
        hours keeps the original rate; changing the employee takes the rate
        of the new employee.remaining_amount
        """
        for timesheet in self:
            timesheet.hourly_rate = timesheet.employee_id.hospital_hourly_rate

    @api.depends("employee_id", "date")
    def _compute_department_id(self):
        """Department of the employee on the timesheet date (spec 3).

        Taken from the employee version valid on that date and frozen: moving
        the employee to another department later does not move old timesheets
        to another budget.
        """
        for timesheet in self:
            employee = timesheet.employee_id
            if employee and timesheet.date:
                version = employee._get_version(timesheet.date)
                timesheet.department_id = version.department_id or employee.department_id
            else:
                timesheet.department_id = False

    @api.depends("department_id", "date")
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

    def _check_turnstile_edit(self, fnames=None):
        """Staff may not change or delete what the turnstiles recorded.

        The hours of a turnstile event come from the gate, not from the
        employee: only the department head and finance may correct them.
        ``fnames``: the fields being written; None for a deletion.
        """
        if self.env.su or self.env.user.has_group("hospital_budget.group_budget_head"):
            return
        if fnames is not None and not {"employee_id", "date", "hours", "external_id"} & set(fnames):
            return
        if self.filtered("external_id"):
            raise UserError(
                _(
                    "Timesheets recorded by the turnstiles can only be corrected "
                    "by the department head or finance."
                )
            )

    @api.model
    def _check_external_ids(self, vals_list):
        """A turnstile event can be imported only once.

        Readable error for server-side callers (the DB unique constraint would
        raise a raw psycopg2 error). The constraint still guards concurrent
        inserts, which the turnstile controller handles. sudo: the duplicate
        may belong to a timesheet the caller cannot read.
        """
        event_ids = [vals["external_id"] for vals in vals_list if vals.get("external_id")]
        if not event_ids:
            return
        if len(event_ids) != len(set(event_ids)) or self.sudo().search_count(
            [("external_id", "in", event_ids)], limit=1
        ):
            raise ValidationError(_("This turnstile event has already been imported."))

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        # the default (the user's own employee) is applied later, in super()
        default_employee = self.default_get(["employee_id"]).get("employee_id")
        for vals in vals_list:
            self._check_hours_value(vals.get("hours"))
            if not vals.get("employee_id", default_employee):
                raise ValidationError(
                    _("Choose an employee: your user is not linked to an employee card.")
                )
        self._check_external_ids(vals_list)
        timesheets = super().create(vals_list)
        self._notify_budgets(timesheets.budget_id)
        return timesheets

    def write(self, vals):
        if not self.env.su and COMPUTED_FIELDS & vals.keys():
            raise UserError(_("The rate, cost, department and budget of a timesheet are computed."))
        self._check_turnstile_edit(vals)
        if "hours" in vals:
            self._check_hours_value(vals["hours"])
        budgets_before = self.budget_id
        res = super().write(vals)
        if {"employee_id", "date"} & vals.keys():
            # record rules are checked on the records before the write; check
            # them again on the result, so staff cannot hand a timesheet over
            # to someone else (or a head to another department)
            self.check_access("write")
        # a correction may move the timesheet to another budget: refresh both
        self._notify_budgets(budgets_before | self.budget_id)
        return res

    def unlink(self):
        self._check_turnstile_edit()
        budgets = self.budget_id
        res = super().unlink()
        self._notify_budgets(budgets)
        return res

    # ------------------------------------------------------------------
    # Real-time notifications
    # ------------------------------------------------------------------

    @api.model
    def _notify_budgets(self, budgets):
        """Tell the open dashboards which budgets changed (spec 7).

        The notification goes only to the users who may see the budget
        (spec 8): the finance group and the heads of the budget's department.
        Every web client is already subscribed to the channels of its groups
        and of its partner, so no extra channel is needed. Only the budget id
        is sent: the dashboard reloads the chart itself, with the access
        rights of its user. bus.bus stores the notification on commit and
        sends it after the commit, so a rolled-back timesheet is never
        announced. It also schedules the exhaustion check of the budgets
        (spec 5).
        """
        finance = self.env.ref("hospital_budget.group_budget_manager")
        head_group = self.env.ref("hospital_budget.group_budget_head")
        # sudo: staff saving a timesheet may not read who heads the department
        for budget in budgets.sudo():
            message = {"budget_id": budget.id}
            finance._bus_send(BUDGET_UPDATED, message)
            # heads as the access rules define them: the department's manager
            # and head-group members working in the department
            department = budget.department_id
            heads = department.manager_id.user_id | department.member_ids.user_id.filtered(
                lambda user: head_group in user.all_group_ids
            )
            heads.partner_id._bus_send(BUDGET_UPDATED, message)
        budgets._schedule_exhaustion_check()
