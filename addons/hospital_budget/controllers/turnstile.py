import logging

from psycopg2 import errors

from odoo import _, http
from odoo.exceptions import AccessError, UserError
from odoo.http import request

_logger = logging.getLogger(__name__)

ENTRY_KEYS = ("event_id", "badge", "date", "hours")


class TurnstileController(http.Controller):
    """Endpoint used by the turnstile integration to push worked hours."""

    @http.route("/hospital/api/timesheets", type="jsonrpc", auth="user", methods=["POST"])
    def import_timesheets(self, entries, **kwargs):
        """Import a batch of turnstile events.

        Each entry looks like::

            {"event_id": "T-1042", "badge": "0042", "date": "2026-11-26", "hours": 8}

        Idempotent: an event that was already imported is skipped, not
        failed, so a batch re-sent after a timeout is answered normally. That
        also holds when the same batch is being imported concurrently: the
        second insert of an event hits the unique constraint on external_id
        and is skipped.

        The batch is a single transaction - no manual commit - so the answer
        is sent only once the batch is committed, and Odoo retries the whole
        request on a serialization failure. Every entry is created in its own
        savepoint: an invalid entry (unknown badge, impossible hours) is
        reported in "errors" and does not reject the rest of the batch.
        """
        if not request.env.user.has_group("hospital_budget.group_turnstile"):
            raise AccessError(_("Only the turnstile integration may import timesheets."))
        if not isinstance(entries, list):
            raise UserError(_("'entries' must be a list."))

        # sudo: the integration records the hours of every employee and finds
        # them by badge, a field restricted to HR. The group check above is
        # the authorization; nothing else in this request runs as superuser.
        Timesheet = request.env["hospital.timesheet"].sudo()
        result = {"created": 0, "skipped": 0, "failed": 0, "errors": []}

        def fail(entry, reason):
            event_id = entry.get("event_id") if isinstance(entry, dict) else None
            result["errors"].append({"event_id": event_id, "error": reason})

        valid = []
        for entry in entries:
            if not isinstance(entry, dict) or any(key not in entry for key in ENTRY_KEYS):
                fail(entry, "missing keys, expected %s" % ", ".join(ENTRY_KEYS))
            else:
                valid.append(entry)

        event_ids = {str(entry["event_id"]) for entry in valid}
        seen = set(Timesheet.search([("external_id", "in", list(event_ids))]).mapped("external_id"))
        badges = {str(entry["badge"]) for entry in valid}
        employees = {
            employee.barcode: employee
            for employee in request.env["hr.employee"]
            .sudo()
            .search([("barcode", "in", list(badges))])
        }

        for entry in valid:
            event_id = str(entry["event_id"])
            if event_id in seen:  # already imported, or twice in this batch
                result["skipped"] += 1
                continue
            employee = employees.get(str(entry["badge"]))
            if not employee:
                fail(entry, "unknown badge %s" % entry["badge"])
                continue
            try:
                with request.env.cr.savepoint():
                    Timesheet.create(
                        {
                            "employee_id": employee.id,
                            "date": entry["date"],
                            "hours": entry["hours"],
                            "external_id": event_id,
                        }
                    )
            except errors.UniqueViolation:
                # the same event was committed by a concurrent request
                result["skipped"] += 1
            except (UserError, ValueError, TypeError) as error:
                fail(entry, str(error))
            else:
                result["created"] += 1
            seen.add(event_id)

        result["failed"] = len(result["errors"])
        if result["errors"]:
            _logger.warning(
                "Turnstile import: %d entries rejected: %s", result["failed"], result["errors"]
            )
        _logger.info(
            "Turnstile import: %d created, %d skipped, %d failed",
            result["created"],
            result["skipped"],
            result["failed"],
        )
        return result
