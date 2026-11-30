from odoo.tests import HttpCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestTimesheetWebForm(HttpCase):
    """A nurse without HR rights fills the timesheet form in the web client."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.nurse = new_test_user(cls.env, login="form_nurse", groups="base.group_user")
        department = cls.env["hr.department"].create({"name": "Form ward"})
        cls.employee = cls.env["hr.employee"].create(
            {
                "name": "Form Nurse",
                "department_id": department.id,
                "user_id": cls.nurse.id,
                "hospital_hourly_rate": 100.0,
            }
        )

    def test_onchange_of_hours_as_staff(self):
        """The same onchange call the web form sends when the hours change.

        It reads the employee as the nurse; a private hr.employee field
        without groups (hospital_hourly_rate) made it raise AccessError, so
        staff could not save a timesheet in the web client at all.
        """
        self.authenticate("form_nurse", "form_nurse")
        values = {
            "employee_id": self.employee.id,
            "date": "2026-04-06",
            "hours": 7.5,
            "hourly_rate": 100,
            "cost": 0,
            "external_id": False,
            "note": False,
        }
        spec = {
            "employee_id": {"fields": {"display_name": {}}},
            "date": {},
            "hours": {},
            "hourly_rate": {},
            "cost": {},
            "external_id": {},
            "note": {},
            "display_name": {},
        }
        result = self.make_jsonrpc_request(
            "/web/dataset/call_kw/hospital.timesheet/onchange",
            {
                "model": "hospital.timesheet",
                "method": "onchange",
                "args": [[], values, ["hours"], spec],
                "kwargs": {"context": {"lang": "en_US", "tz": False, "uid": self.nurse.id}},
            },
        )
        self.assertEqual(result["value"]["cost"], 750.0)
