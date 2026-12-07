"""The department head to HR approval flow, and the native reports."""

import frappe
from frappe.model.workflow import apply_workflow, get_transitions
from frappe.utils import add_days

from hikvision_integration import axon_engine
from hikvision_integration.hikvision_integration.report.attendance_exception_summary import (
	attendance_exception_summary as summary,
)
from hikvision_integration.hikvision_integration.report.unmatched_punches import unmatched_punches
from hikvision_integration.tests.test_safety import SafetyBase, make_user


class TestWorkflow(SafetyBase):
	def setUp(self):
		super().setUp()
		self.department = self.make_department("Hik Test A " + frappe.generate_hash(length=5))
		self.other_department = self.make_department("Hik Test B " + frappe.generate_hash(length=5))
		frappe.db.set_value("Employee", self.employee, "department", self.department)
		self.head = make_user("hik-head@example.com", ["Employee", "Attendance Reviewer"])
		self.other_head = make_user("hik-head2@example.com", ["Employee", "Attendance Reviewer"])
		settings = frappe.get_doc("Biometric Attendance Settings")
		settings.set("department_reviewers", [
			{"department": self.department, "user": self.head},
			{"department": self.other_department, "user": self.other_head},
		])
		settings.save(ignore_permissions=True)
		self.punch(7, "IN")
		self.sync()
		self.name = self.anomaly().name

	def make_department(self, label):
		existing = frappe.db.get_value("Department", {"department_name": label})
		if existing:
			return existing
		return frappe.get_doc({"doctype": "Department", "department_name": label,
			"company": self.company}).insert(ignore_permissions=True).name

	def doc(self):
		return frappe.get_doc("Attendance Anomaly", self.name)

	def actions(self):
		return sorted({t["action"] for t in get_transitions(self.doc())})

	def visible(self):
		return frappe.get_list("Attendance Anomaly", filters={"name": self.name}, pluck="name")

	def explain(self, text="Left through the back gate"):
		frappe.set_user(self.head)
		doc = self.doc()
		doc.employee_justification = text
		doc.save()
		apply_workflow(self.doc(), "Send to HR")

	def test_exception_carries_department(self):
		self.assertEqual(self.doc().department, self.department)

	def test_head_sees_only_own_department(self):
		frappe.set_user(self.head)
		self.assertEqual(self.visible(), [self.name])
		self.assertTrue(frappe.has_permission("Attendance Anomaly", "read", self.doc()))
		frappe.set_user(self.other_head)
		self.assertEqual(self.visible(), [])
		self.assertFalse(frappe.has_permission("Attendance Anomaly", "read", self.doc()))

	def test_head_explains_then_hr_approves(self):
		frappe.set_user(self.head)
		self.assertEqual(self.actions(), [])
		self.explain()
		self.assertEqual(self.doc().status, "Under HR Review")
		self.assertEqual(self.actions(), [])
		doc = self.doc()
		doc.employee_justification = "changed my mind"
		self.assertRaises(frappe.PermissionError, doc.save)

		frappe.set_user(self.hr)
		self.assertEqual(self.actions(), ["Approve", "Dismiss", "Reject"])
		doc = self.doc()
		doc.hr_approved_out_time = f"{self.day} 17:00:00"
		doc.save()
		apply_workflow(self.doc(), "Approve")
		frappe.set_user("Administrator")
		att = self.attendance()
		self.assertEqual((att.status, att.custom_is_anomaly), ("Present", 0))
		self.assertEqual(self.doc().employee_justification, "Left through the back gate")
		self.sync()
		self.assertEqual(self.attendance().status, "Present")

	def test_head_cannot_approve_or_set_out_time(self):
		frappe.set_user(self.head)
		doc = self.doc()
		doc.hr_approved_out_time = f"{self.day} 23:00:00"
		doc.employee_justification = "x"
		doc.save()
		self.assertFalse(self.doc().hr_approved_out_time)
		doc = self.doc()
		doc.status = "Approved"
		self.assertRaises(frappe.ValidationError, doc.save)
		self.assertRaises(frappe.PermissionError, axon_engine.resolve_anomaly_batch, [self.name], "REMOTE_DUTY")

	def test_send_back_needs_note(self):
		self.explain()
		frappe.set_user(self.hr)
		self.assertNotIn("Send Back", self.actions())
		doc = self.doc()
		doc.hr_note = "Which gate?"
		doc.save()
		self.assertIn("Send Back", self.actions())
		apply_workflow(self.doc(), "Send Back")
		self.assertEqual(self.doc().status, "Pending Appeal")

	def test_only_hr_manager_reopens(self):
		frappe.set_user(self.hr)
		apply_workflow(self.doc(), "Reject")
		self.assertEqual(self.actions(), [])
		result = axon_engine.resolve_anomaly_batch([self.name], "REMOTE_DUTY")
		self.assertEqual((result["updated"], result["skipped"]), (0, 1))
		frappe.set_user(self.hr_manager)
		apply_workflow(self.doc(), "Reopen")
		doc = self.doc()
		doc.hr_approved_out_time = f"{self.day} 17:00:00"
		doc.save()
		apply_workflow(self.doc(), "Approve")
		apply_workflow(self.doc(), "Reopen")
		apply_workflow(self.doc(), "Reject")
		frappe.set_user("Administrator")
		self.assertEqual(self.attendance().status, "Absent")

	def test_open_count_includes_both_open_states(self):
		args = (self.company, str(self.day), str(self.day))
		before = axon_engine.get_pending_anomalies_count(*args)
		self.explain()
		frappe.set_user(self.hr)
		self.assertEqual(axon_engine.get_pending_anomalies_count(*args), before)

	def test_summary_report(self):
		frappe.set_user(self.hr)
		_, data = summary.execute({"from_date": self.day, "to_date": self.day, "department": self.department})
		self.assertEqual((data[0]["awaiting_explanation"], data[0]["payroll"]), (1, "1 still open"))

	def test_unmatched_report(self):
		frappe.get_doc({"doctype": "Hikvision Event", "employee_no": "999999", "employee_name": "No Body",
			"device_serial": "TEST", "event_time": f"{self.day} 07:00:00", "processed": -1}).insert(ignore_permissions=True)
		_, data = unmatched_punches.execute({"from_date": add_days(self.day, -1), "to_date": self.day})
		self.assertIn("999999", [row["employee_no"] for row in data])

	def test_shift_matrix_from_settings(self):
		self.assertIn("Security", axon_engine.get_department_shift_matrix())
		settings = frappe.get_doc("Biometric Attendance Settings")
		settings.set("department_shifts", [])
		settings.append("department_shifts", {"department_keyword": "Hik Test", "shift_type": "Standard Day Shift"})
		settings.sync_days = 5
		settings.save(ignore_permissions=True)
		frappe.clear_document_cache("Biometric Attendance Settings")
		self.assertEqual(axon_engine.get_candidate_shifts(self.department), ["Standard Day Shift"])
		self.assertEqual(axon_engine.get_sync_days(), 5)
		settings.set("department_shifts", [])
		settings.sync_days = 3
		settings.save(ignore_permissions=True)
