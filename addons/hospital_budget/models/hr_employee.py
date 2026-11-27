from odoo import fields, models


class HrEmployee(models.Model):
    _inherit = "hr.employee"

    hospital_hourly_rate = fields.Float(
        string="Hourly Rate",
        tracking=True,
        help="Gross hourly rate used to cost the hospital timesheets of the employee.",
    )
