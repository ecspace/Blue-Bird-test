{
    "name": "Hospital Budget",
    "summary": "Real-time payroll budget of hospital departments, fed by staff timesheets",
    "description": """
Hospital Budget
===============

* Payroll budgets per hospital department and period
* Staff timesheets are costed with the employee's hourly rate
* The spent amount of a budget is the sum of its timesheets, exact at any moment
* Finance is notified once when a budget is exhausted
* Turnstile integration: batch import endpoint
* Real-time spending chart over websockets
    """,
    "version": "19.0.1.0.0",
    "author": "ecspace",
    "category": "Human Resources",
    "license": "LGPL-3",
    "depends": ["hr", "mail", "bus", "web"],
    "data": [
        "security/hospital_budget_security.xml",
        "security/ir.model.access.csv",
        "data/hospital_budget_cron.xml",
        "views/hospital_timesheet_views.xml",
        "views/hospital_budget_views.xml",
        "views/hr_employee_views.xml",
        "views/hospital_dashboard_action.xml",
        "views/menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "hospital_budget/static/src/dashboard/*.js",
            "hospital_budget/static/src/dashboard/*.xml",
            "hospital_budget/static/src/dashboard/*.scss",
        ],
    },
    "installable": True,
    "application": True,
}
