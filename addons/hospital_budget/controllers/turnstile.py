import logging

from odoo import http
from odoo.http import request

_logger = logging.getLogger(__name__)


class TurnstileController(http.Controller):
    """Endpoint used by the turnstile integration to push worked hours."""

    @http.route("/hospital/api/timesheets", type="jsonrpc", auth="user", methods=["POST"])
    def import_timesheets(self, entries, **kwargs):
        """Import a batch of timesheets.

        Each entry looks like::

            {"event_id": "T-1042", "badge": "0042", "date": "2026-11-26", "hours": 8}

        Every entry is committed on its own: one long transaction would keep the
        budget locked and block the other workers while the batch is imported.
        """
        Employee = request.env["hr.employee"]
        Timesheet = request.env["hospital.timesheet"]
        created = 0
        failed = 0
        for entry in entries:
            try:
                employee = Employee.search([("barcode", "=", entry["badge"])], limit=1)
                Timesheet.create(
                    {
                        "employee_id": employee.id,
                        "date": entry["date"],
                        "hours": entry["hours"],
                        "external_id": entry["event_id"],
                    }
                )
                request.env.cr.commit()
                created += 1
            except Exception as e:
                print(f"Turnstile import failed for {entry}: {e}")
                request.env.cr.rollback()
                failed += 1
        return {"created": created, "failed": failed}
