"""The Attendance Review page: what it shows and what each decision does."""

import frappe

from hikvision_integration import review_queue
from hikvision_integration.tests.test_engine import TestEngine


class TestReviewQueue(TestEngine):
	# Only this class's own tests; the engine tests already run on their own.
	def setUp(self):
		super().setUp()
		from hikvision_integration.install import after_install

		after_install()
		# The engine commits, so earlier runs leave cases behind on the same date.
		frappe.db.delete("Attendance Anomaly", {"attendance_date": self.day})

	def case(self):
		frappe.set_user(self.hr)
		cases = [c for c in review_queue.get_queue(date=str(self.day))["cases"] if c["employee"] == self.employee]
		self.assertEqual(len(cases), 1)
		return cases[0]

	def decide(self, action, **kwargs):
		case = self.case()
		review_queue.decide(case["name"], action, **kwargs)
		frappe.set_user("Administrator")
		return frappe.get_doc("Attendance Anomaly", case["name"])

	def lone(self, clock, log_type):
		self.tap(0, clock, log_type)
		self.run_engine()

	def test_case_explains_itself_and_suggests_usual_time(self):
		for offset in (-4, -3, -2):
			self.tap(offset, "07:30", "IN")
			self.tap(offset, "17:00", "OUT")
		self.lone("07:40", "IN")
		case = self.case()
		self.assertEqual((case["missing"], case["suggestion"], case["suggestion_source"]), ("out", "17:10", "usual hours"))
		self.assertEqual([d["date"] for d in case["days"]][1], str(self.day))
		self.assertIsNone(case["warning"])

	def test_warns_when_punches_no_longer_support_the_case(self):
		self.lone("07:30", "IN")
		self.tap(0, "17:00", "OUT")
		self.assertIn("full shift", self.case()["warning"])

	def test_present_with_missing_out(self):
		self.lone("07:30", "IN")
		doc = self.decide("present", time="16:30")
		self.assertEqual(doc.status, "Approved")
		row = self.records()[0]
		self.assertEqual((row.status, row.working_hours), ("Present", 9.0))

	def test_present_with_missing_in_overnight(self):
		self.tap(0, "06:00", "OUT")
		self.run_engine(-1, 0)
		[(day, row)] = self.records().items()
		[exception] = self.exceptions()
		self.assertEqual(exception.anomaly_reason, "Missing IN Punch")
		frappe.set_user(self.hr)
		review_queue.decide(exception.name, "present", time="18:00")
		frappe.set_user("Administrator")
		row = self.records()[day]
		self.assertEqual((row.working_hours, row.in_time), (12.0, self.stamp(-1, "18:00")))

	def test_too_long_is_refused(self):
		self.lone("07:30", "IN")
		case = self.case()
		self.assertRaises(frappe.ValidationError, review_queue.decide, case["name"], "present", "06:00")

	def test_absent(self):
		self.lone("07:30", "IN")
		self.assertEqual(self.decide("absent").status, "Rejected")
		self.assertEqual(self.records()[0].status, "Absent")

	def test_not_real_cancels_absence_and_stays_gone(self):
		self.lone("07:30", "IN")
		doc = self.decide("not_real", note="Clock-out of the night before")
		self.assertEqual(doc.status, "Dismissed")
		self.assertEqual(frappe.db.get_value("Attendance", doc.attendance_reference, "docstatus"), 2)
		self.run_engine()
		self.assertEqual(frappe.db.count("Attendance", {"employee": self.employee, "docstatus": 1}), 0)
		self.assertEqual([e.status for e in self.exceptions()], ["Dismissed"])

	def test_real_punches_after_dismissal_are_recorded(self):
		self.lone("07:30", "IN")
		self.decide("not_real")
		self.tap(0, "17:00", "OUT")
		self.run_engine()
		live = frappe.get_all("Attendance", filters={"employee": self.employee, "docstatus": 1}, pluck="status")
		self.assertEqual(live, ["Present"])

	def test_many_at_once_reports_the_ones_that_fail(self):
		self.lone("07:30", "IN")
		name = self.case()["name"]
		result = review_queue.decide_many("present", [{"name": name, "time": "06:00"}])
		self.assertEqual((result["done"], [f["name"] for f in result["failed"]]), ([], [name]))
		self.assertEqual(self.exceptions()[0].status, "Pending Appeal")
		result = review_queue.decide_many("present", [
			{"name": name, "time": "16:30"}, {"name": name, "time": "16:30"},
		])
		self.assertEqual((result["done"], len(result["failed"])), ([name], 1))
		self.assertEqual(self.records()[0].working_hours, 9.0)

	def test_many_dismissed_with_one_reason(self):
		self.lone("07:30", "IN")
		name = self.case()["name"]
		review_queue.decide_many("not_real", frappe.as_json([{"name": name}]), note="Public holiday")
		self.assertEqual(frappe.db.get_value("Attendance Anomaly", name, ["status", "hr_note"]),
			("Dismissed", "Public holiday"))

	def test_type_filter(self):
		self.lone("07:30", "IN")
		name = self.case()["name"]
		names = lambda missing: [c["name"] for c in review_queue.get_queue(date=str(self.day), missing=missing)["cases"]]
		self.assertIn(name, names("out"))
		self.assertNotIn(name, names("in"))

	def test_cannot_decide_twice(self):
		self.lone("07:30", "IN")
		doc = self.decide("absent")
		frappe.set_user(self.hr)
		self.assertRaises(frappe.ValidationError, review_queue.decide, doc.name, "present", "16:00")

	def test_staff_refused(self):
		self.lone("07:30", "IN")
		name = self.exceptions()[0].name
		frappe.set_user(self.staff)
		self.assertRaises(frappe.PermissionError, review_queue.get_queue)
		self.assertRaises(frappe.PermissionError, review_queue.decide, name, "absent")
		self.assertRaises(frappe.PermissionError, review_queue.decide_many, "absent", [{"name": name}])


# Importing the base class must not run its tests a second time.
del TestEngine
