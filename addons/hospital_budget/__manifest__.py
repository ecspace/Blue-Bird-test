{
    "name": "Hospital Budget",
    "summary": "Real-time payroll budget of hospital departments, fed by staff timesheets",
    "description": """
Hospital Budget
===============

* Payroll budgets per hospital department and period
* Staff timesheets are costed with the employee's hourly rate
* The spent amount of a budget is updated instantly with every timesheet
* Safe under heavy concurrent load thanks to automatic retries
* Turnstile integration: batch import endpoint
* Real-time spending chart over websockets
    """,
    "version": "19.0.1.0.0",
    "category": "Human Resources",
    "license": "LGPL-3",
    "depends": ["hr", "mail", "bus", "web"],
    "external_dependencies": {"python": ["tenacity"]},
    "data": [
        "security/hospital_budget_security.xml",
        "security/ir.model.access.csv",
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
