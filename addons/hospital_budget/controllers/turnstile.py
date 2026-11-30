import logging

from psycopg2 import errors

from odoo import _, fields, http
from odoo.exceptions import AccessError, UserError
from odoo.http import request

_logger = logging.getLogger(__name__)

ENTRY_KEYS = ("event_id", "badge", "date", "hours")


def parse_entry(entry):
    """Check one turnstile entry and return (event_id, badge, date, hours).

    Raises ValueError with a message the integration can act on: a broken
    device must get "hours must be a number", not a Python error.
    """
    if not isinstance(entry, dict) or any(key not in entry for key in ENTRY_KEYS):
        raise ValueError(f"missing keys, expected {', '.join(ENTRY_KEYS)}")
    event_id = str(entry["event_id"] if entry["event_id"] is not None else "").strip()
    if not event_id:
        raise ValueError("event_id is empty")
    badge = str(entry["badge"] if entry["badge"] is not None else "").strip()
    if not badge:
        raise ValueError("badge is empty")
    hours = entry["hours"]
    if isinstance(hours, bool) or not isinstance(hours, int | float):
        raise ValueError("hours must be a number")
    if not isinstance(entry["date"], str):
        raise ValueError("date must be a string YYYY-MM-DD")
    try:
        day = fields.Date.to_date(entry["date"])
    except ValueError:
        raise ValueError("date must be a string YYYY-MM-DD") from None
    return event_id, badge, day, hours


class TurnstileController(http.Controller):
    """Endpoint used by the turnstile integration to push worked hours."""

    @http.route("/hospital/api/timesheets", type="jsonrpc", auth="user", methods=["POST"])
    def import_timesheets(self, entries=None, **kwargs):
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
            try:
                valid.append((entry, *parse_entry(entry)))
            except ValueError as error:
                fail(entry, str(error))

        event_ids = {event_id for _entry, event_id, _badge, _day, _hours in valid}
        seen = set(Timesheet.search([("external_id", "in", list(event_ids))]).mapped("external_id"))
        badges = {badge for _entry, _event_id, badge, _day, _hours in valid}
        employees = {
            employee.barcode: employee
            for employee in request.env["hr.employee"]
            .sudo()
            .search([("barcode", "in", list(badges))])
        }

        for entry, event_id, badge, day, hours in valid:
            if event_id in seen:  # already imported, or twice in this batch
                result["skipped"] += 1
                continue
            employee = employees.get(badge)
            if not employee:
                fail(entry, f"unknown badge {badge}")
                continue
            try:
                with request.env.cr.savepoint():
                    Timesheet.create(
                        {
                            "employee_id": employee.id,
                            "date": day,
                            "hours": hours,
                            "external_id": event_id,
                        }
                    )
            except errors.UniqueViolation:
                # the same event was committed by a concurrent request
                result["skipped"] += 1
            except UserError as error:
                fail(entry, str(error))
            except errors.IntegrityError:
                # a database check refused the entry: reject it, not the batch
                fail(entry, "rejected by the database")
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
