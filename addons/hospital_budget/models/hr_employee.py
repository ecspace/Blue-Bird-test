from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class HrEmployee(models.Model):
    _inherit = "hr.employee"

    # groups: hr.employee requires it on every field missing from the public
    # profile (hr.employee.public); without it, reading any employee field as a
    # non-HR user (e.g. the employee name in a timesheet form) raises AccessError
    hospital_hourly_rate = fields.Float(
        string="Hourly Rate",
        groups="hr.group_hr_user",
        tracking=True,
        help="Gross hourly rate used to cost the hospital timesheets of the employee.",
    )

    @api.constrains("hospital_hourly_rate")
    def _check_hospital_hourly_rate(self):
        for employee in self:
            if employee.hospital_hourly_rate < 0:
                raise ValidationError(_("The hourly rate cannot be negative."))
