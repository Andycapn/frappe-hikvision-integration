"""Permission and attendance-protection tests."""

from datetime import timedelta

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_datetime, getdate

from hikvision_integration import api, axon_engine

SHIFTS = {
	"Operations Morning Shift": ("06:00:00", "14:00:00"),
	"Operations Afternoon Shift": ("14:00:00", "22:00:00"),
	"Operations Night Shift": ("22:00:00", "06:00:00"),
	"Security Day Shift": ("06:00:00", "18:00:00"),
	"Security Night Shift": ("18:00:00", "06:00:00"),
	"Standard Day Shift": ("07:30:00", "17:00:00"),
}


def make_user(email, roles):
	if not frappe.db.exists("User", email):
		frappe.get_doc({"doctype": "User", "email": email, "first_name": email.split("@")[0],
			"send_welcome_email": 0}).insert(ignore_permissions=True)
	user = frappe.get_doc("User", email)
	user.set("roles", [])
	for role in roles:
		user.append("roles", {"role": role})
	user.save(ignore_permissions=True)
	return email


class TestSafety(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		axon_engine.setup_custom_fields()
		for name, (start, end) in SHIFTS.items():
			if not frappe.db.exists("Shift Type", name):
				frappe.get_doc({"doctype": "Shift Type", "__newname": name, "name": name,
					"start_time": start, "end_time": end}).insert(ignore_permissions=True)
		self.company = frappe.get_all("Company", pluck="name", limit=1)[0]
		gender = frappe.get_all("Gender", pluck="name", limit=1)[0]
		self.employee = frappe.get_doc({
			"doctype": "Employee", "first_name": "Safety " + frappe.generate_hash(length=6),
			"company": self.company, "gender": gender, "date_of_birth": "1990-01-01",
			"date_of_joining": "2020-01-01", "status": "Active",
		}).insert(ignore_permissions=True).name
		self.day = getdate(add_days(getdate(), -2))
		self.hr = make_user("hik-hr@example.com", ["HR User"])
		self.hr_manager = make_user("hik-hrm@example.com", ["HR Manager"])
		self.staff = make_user("hik-staff@example.com", ["Employee"])

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	# helpers
	def punch(self, hour, log_type):
		frappe.get_doc({"doctype": "Employee Checkin", "employee": self.employee, "log_type": log_type,
			"time": get_datetime(f"{self.day} {hour:02d}:00:00")}).insert(ignore_permissions=True)

	def sync(self):
		return axon_engine.run_axon_attendance(from_date=str(self.day), to_date=str(self.day), employee=self.employee)

	def attendance(self):
		rows = frappe.get_all("Attendance", filters={"employee": self.employee, "attendance_date": self.day},
			fields=["name", "status", "docstatus", "out_time", "custom_is_anomaly"])
		self.assertEqual(len(rows), 1, rows)
		return rows[0]

	def anomaly(self):
		return frappe.get_all("Attendance Anomaly", filters={"employee": self.employee},
			fields=["name", "status", "employee_justification"])[0]

	def manual_attendance(self, **extra):
		doc = frappe.get_doc({"doctype": "Attendance", "employee": self.employee, "company": self.company,
			"attendance_date": self.day, "status": "Present", **extra})
		doc.insert(ignore_permissions=True)
		doc.submit()
		return doc

	# permissions
	def test_staff_cannot_use_hr_methods(self):
		frappe.set_user(self.staff)
		calls = [
			lambda: axon_engine.process_axon_attendance(),
			lambda: axon_engine.resolve_anomaly_batch([], "REMOTE_DUTY"),
			lambda: axon_engine.get_anomalies_for_review(),
			lambda: axon_engine.get_control_center_kpis(),
			lambda: axon_engine.get_pending_anomalies_count(),
			lambda: api.enqueue_process_unprocessed_events(),
			lambda: api.enqueue_fill_missing_attendance_ids(),
		]
		for call in calls:
			self.assertRaises(frappe.PermissionError, call)
		self.assertFalse(frappe.has_permission("Attendance Anomaly", "read"))
		self.assertFalse(frappe.has_permission("Hikvision Event", "read"))

	def test_hr_permissions(self):
		frappe.set_user(self.hr)
		axon_engine.get_anomalies_for_review()
		axon_engine.get_control_center_kpis()
		axon_engine.process_axon_attendance(employee=self.employee)
		self.assertTrue(frappe.has_permission("Attendance Anomaly", "write"))
		self.assertFalse(frappe.has_permission("Attendance Anomaly", "delete"))
		self.assertTrue(frappe.has_permission("Hikvision Event", "read"))
		self.assertFalse(frappe.has_permission("Hikvision Event", "write"))
		self.assertRaises(frappe.PermissionError, api.enqueue_process_unprocessed_events)
		frappe.set_user(self.hr_manager)
		self.assertTrue(frappe.has_permission("Attendance Anomaly", "delete"))
		self.assertEqual(api.enqueue_process_unprocessed_events()["status"], "enqueued")

	def test_unknown_action_refused(self):
		self.assertRaises(frappe.ValidationError, axon_engine.resolve_anomaly_batch, [], "DELETE")

	# engine behaviour that must keep working
	def test_complete_day_is_present(self):
		self.punch(7, "IN")
		self.punch(17, "OUT")
		self.sync()
		self.assertEqual(self.attendance().status, "Present")
		self.sync()
		self.assertEqual(self.attendance().status, "Present")

	def test_late_out_punch_corrects_absent_and_closes_exception(self):
		self.punch(7, "IN")
		self.sync()
		self.assertEqual(self.attendance().status, "Absent")
		self.assertEqual(self.anomaly().status, "Pending Appeal")
		self.punch(17, "OUT")
		self.sync()
		att = self.attendance()
		self.assertEqual((att.status, att.custom_is_anomaly, att.docstatus), ("Present", 0, 1))
		self.assertEqual(self.anomaly().status, "Approved")

	# protection
	def test_hr_approval_is_not_reverted(self):
		self.punch(7, "IN")
		self.sync()
		frappe.set_user(self.hr)
		axon_engine.resolve_anomaly_batch([self.anomaly().name], "REMOTE_DUTY")
		frappe.set_user("Administrator")
		self.assertEqual(self.attendance().status, "Present")
		self.sync()
		att = self.attendance()
		self.assertEqual((att.status, att.custom_is_anomaly), ("Present", 0))

	def test_hr_rejection_is_not_overwritten(self):
		self.punch(7, "IN")
		self.sync()
		frappe.set_user(self.hr)
		axon_engine.resolve_anomaly_batch([self.anomaly().name], "UNEXCUSED_ABSENT")
		frappe.set_user("Administrator")
		self.punch(17, "OUT")
		self.sync()
		self.assertEqual(self.attendance().status, "Absent")

	def test_manual_attendance_untouched(self):
		self.manual_attendance()
		self.punch(7, "IN")
		self.sync()
		self.assertEqual(self.attendance().status, "Present")
		self.assertFalse(frappe.db.exists("Attendance Anomaly", {"employee": self.employee}))
		self.assertFalse(frappe.db.exists("Shift Assignment", {"employee": self.employee}))

	def test_on_leave_untouched(self):
		doc = self.manual_attendance()
		frappe.db.set_value("Attendance", doc.name, {"status": "On Leave", "in_time": f"{self.day} 07:00:00"})
		self.punch(7, "IN")
		self.punch(17, "OUT")
		self.sync()
		self.assertEqual(self.attendance().status, "On Leave")

	def test_cancelled_stays_cancelled(self):
		self.manual_attendance().cancel()
		self.punch(7, "IN")
		self.punch(17, "OUT")
		self.sync()
		self.assertEqual(self.attendance().docstatus, 2)

	def test_sync_without_dates_is_limited(self):
		message = axon_engine.run_axon_attendance(employee=self.employee)
		self.assertIn(str(add_days(getdate(), -axon_engine.DEFAULT_SYNC_DAYS)), message)

	# mobile
	def test_mobile_only_uses_linked_user(self):
		frappe.db.set_value("Employee", self.employee, "employee_name", "hik-staff")
		self.assertIsNone(api._get_employee_for_user(self.staff))
		frappe.db.set_value("Employee", self.employee, "user_id", self.staff)
		self.assertEqual(api._get_employee_for_user(self.staff), self.employee)
