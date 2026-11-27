# Hospital Budget

Production-ready Odoo 19 module that keeps the payroll budget of every hospital
department up to date in real time.

## How it works

- A **budget** belongs to a department and a period and has a planned amount.
- Staff log **timesheets**; each one is costed with the employee's hourly rate.
- The spent amount of the budget is updated **instantly** with every timesheet, so
  reading the budget never requires an aggregation.
- A timesheet that does not fit into the remaining budget is rejected, so a budget
  can never be overspent.

## Concurrency

Hundreds of timesheets per minute are no problem. When two timesheets update the
same budget at the same moment, the update is retried automatically (see
`_increment_budget`), so the user never sees a concurrency error.

## Real-time dashboard

**Hospital Budget → Budget Dashboard** shows the cumulative spending of a budget
against the plan. Updates are pushed over websockets, there is no polling. The
updates are only sent to finance managers.

## Turnstile integration

`POST /hospital/api/timesheets` imports batches of turnstile events. The import is
idempotent: an event that was already imported is ignored thanks to the unique
constraint on `external_id`.

## Security

- Staff see and edit only their own timesheets.
- Department heads see the budget and the timesheets of their department.
- Finance managers see everything.
- Hourly rates are only visible to HR.

## Tests

```bash
odoo -d <db> -i hospital_budget --test-tags /hospital_budget --stop-after-init
```

The test suite covers the whole module, including concurrent timesheets.
