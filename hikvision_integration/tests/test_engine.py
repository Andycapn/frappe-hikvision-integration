"""Pairing, shift matching and exception timing against a real site."""

from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import add_days, get_datetime, getdate

from hikvision_integration import axon_engine
from hikvision_integration.tests.test_safety import SafetyBase


class TestEngine(SafetyBase):
	def setUp(self):
		super().setUp()
		self.day = getdate(add_days(getdate(), -4))

	def stamp(self, offset, clock):
		return get_datetime(f"{add_days(self.day, offset)} {clock}:00")

	def tap(self, offset, clock, log_type):
		frappe.get_doc({"doctype": "Employee Checkin", "employee": self.employee, "log_type": log_type,
			"time": self.stamp(offset, clock)}).insert(ignore_permissions=True)

	def run_engine(self, first=0, last=0, now=None):
		def go():
			axon_engine.run_axon_attendance(from_date=str(add_days(self.day, first)),
				to_date=str(add_days(self.day, last)), employee=self.employee)

		if now is None:
			return go()
		with patch("frappe.utils.now_datetime", return_value=now):
			go()

	def records(self):
		return {
			(getdate(r.attendance_date) - self.day).days: r
			for r in frappe.get_all("Attendance", filters={"employee": self.employee},
				fields=["name", "attendance_date", "status", "shift", "in_time", "out_time",
					"working_hours", "late_entry", "early_exit", "custom_is_anomaly"])
		}

	def exceptions(self):
		return frappe.get_all("Attendance Anomaly", filters={"employee": self.employee},
			fields=["name", "status", "anomaly_reason", "orphan_in_time", "attendance_date"])

	def make_security(self):
		label = "Security " + frappe.generate_hash(length=5)
		department = frappe.get_doc({"doctype": "Department", "department_name": label,
			"company": self.company}).insert(ignore_permissions=True).name
		frappe.db.set_value("Employee", self.employee, "department", department)

	def test_night_guard_gets_night_shift_and_is_not_late(self):
		self.make_security()
		self.tap(0, "17:41", "IN")
		self.tap(1, "08:00", "OUT")
		self.run_engine(0, 1)
		records = self.records()
		self.assertEqual(list(records), [0])
		row = records[0]
		self.assertEqual((row.status, row.shift, row.late_entry, row.early_exit),
			("Present", "Security Night Shift", 0, 0))
		self.assertEqual(self.exceptions(), [])

	def test_afternoon_worker_gets_afternoon_shift(self):
		self.tap(0, "13:55", "IN")
		self.tap(0, "22:05", "OUT")
		self.run_engine()
		self.assertEqual(self.records()[0].shift, "Operations Afternoon Shift")

	def test_morning_out_on_first_day_of_range_is_not_a_new_shift(self):
		self.make_security()
		self.tap(-1, "18:00", "IN")
		self.tap(0, "05:20", "OUT")
		self.run_engine(0, 0)
		self.assertEqual(self.records(), {})
		self.assertEqual(self.exceptions(), [])

	def test_extra_tap_keeps_day_present(self):
		self.tap(0, "07:30", "IN")
		self.tap(0, "17:00", "OUT")
		self.run_engine()
		self.tap(0, "17:04", "OUT")
		self.run_engine()
		self.assertEqual(self.records()[0].status, "Present")
		self.assertEqual(self.exceptions(), [])

	def test_nothing_is_raised_before_noon_next_day(self):
		self.tap(0, "07:30", "IN")
		self.run_engine(now=self.stamp(1, "11:00"))
		self.assertEqual(self.records(), {})
		self.assertEqual(self.exceptions(), [])
		self.run_engine(now=self.stamp(1, "12:01"))
		self.assertEqual(self.records()[0].status, "Absent")
		self.assertEqual([e.anomaly_reason for e in self.exceptions()], ["Missing OUT Punch"])

	def test_lone_out_is_reported_as_missing_in(self):
		self.tap(0, "17:00", "OUT")
		self.run_engine()
		self.run_engine()
		row = self.records()[0]
		self.assertEqual((row.status, row.in_time, row.custom_is_anomaly), ("Absent", None, 1))
		self.assertEqual(row.out_time, self.stamp(0, "17:00"))
		self.assertEqual([e.anomaly_reason for e in self.exceptions()], ["Missing IN Punch"])

	def test_hr_supplies_missing_in(self):
		self.tap(0, "17:00", "OUT")
		self.run_engine()
		doc = frappe.get_doc("Attendance Anomaly", self.exceptions()[0].name)
		doc.status = "Approved"
		self.assertRaises(frappe.ValidationError, doc.validate)
		doc.hr_approved_in_time = self.stamp(0, "18:00")
		self.assertRaises(frappe.ValidationError, doc.validate)

		frappe.set_user(self.hr)
		doc = frappe.get_doc("Attendance Anomaly", doc.name)
		doc.hr_approved_in_time = self.stamp(0, "07:30")
		doc.save()
		from frappe.model.workflow import apply_workflow
		apply_workflow(doc, "Approve")
		frappe.set_user("Administrator")

		row = self.records()[0]
		self.assertEqual((row.status, row.in_time, row.working_hours, row.custom_is_anomaly),
			("Present", self.stamp(0, "07:30"), 9.5, 0))
		self.run_engine()
		self.assertEqual(self.records()[0].status, "Present")

	def test_bulk_remote_duty_on_missing_in(self):
		self.tap(0, "17:00", "OUT")
		self.run_engine()
		axon_engine.resolve_anomaly_batch([self.exceptions()[0].name], "REMOTE_DUTY")
		row = self.records()[0]
		self.assertEqual((row.status, row.in_time, row.working_hours),
			("Present", self.stamp(0, "17:00") - timedelta(hours=8), 8.0))

	def test_late_in_punch_closes_missing_in(self):
		self.tap(0, "17:00", "OUT")
		self.run_engine()
		self.tap(0, "07:30", "IN")
		self.run_engine()
		self.assertEqual(self.records()[0].status, "Present")
		self.assertEqual(self.exceptions()[0].status, "Approved")

	def test_false_exception_from_the_old_window_closes_itself(self):
		"""What an open exception on the live site looks like after the upgrade."""
		self.make_security()
		self.tap(0, "17:41", "IN")
		self.run_engine(now=self.stamp(1, "15:00"))
		self.assertEqual(self.exceptions()[0].status, "Pending Appeal")
		self.tap(1, "08:00", "OUT")
		self.run_engine(0, 1)
		self.assertEqual(self.records()[0].status, "Present")
		self.assertEqual([e.status for e in self.exceptions()], ["Approved"])
