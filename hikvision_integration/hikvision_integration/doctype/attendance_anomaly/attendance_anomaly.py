# Copyright (c) 2026, Hikvision Integration and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_datetime, time_diff_in_hours

from hikvision_integration.axon_engine import MISSING_IN, late_and_early
from hikvision_integration.review import is_hr


class AttendanceAnomaly(Document):
	def validate(self):
		self.set_department()
		self.check_reviewer_edit()
		if self.status == "Dismissed" and not self.hr_note:
			frappe.throw(_("Add an HR Note saying why this is not a real absence."))
		if self.status == "Approved":
			if self.anomaly_reason == MISSING_IN:
				self.check_approved_in_time()
			else:
				self.check_approved_out_time()

	def check_approved_out_time(self):
		if not self.hr_approved_out_time:
			frappe.throw(_("HR Approved OUT Time is mandatory when approving an Anomaly."))
		in_time = get_datetime(self.orphan_in_time)
		out_time = get_datetime(self.hr_approved_out_time)
		if out_time <= in_time:
			frappe.throw(_("HR Approved OUT Time ({0}) must be after the IN punch ({1}).").format(out_time, in_time))

	def check_approved_in_time(self):
		"""The lone punch was the OUT, so HR supplies the IN."""
		if not self.hr_approved_in_time:
			frappe.throw(_("Approved IN Time is mandatory when the IN punch is missing."))
		out_time = get_datetime(self.orphan_in_time)
		if get_datetime(self.hr_approved_in_time) >= out_time:
			frappe.throw(_("Approved IN Time ({0}) must be before the OUT punch ({1}).").format(self.hr_approved_in_time, out_time))
		self.hr_approved_out_time = out_time

	def set_department(self):
		if self.employee and (self.is_new() or not self.department):
			self.department = frappe.db.get_value("Employee", self.employee, "department")

	def check_reviewer_edit(self):
		"""A department head may only write while the exception is waiting for them."""
		if self.flags.ignore_permissions or is_hr():
			return
		before = self.get_doc_before_save()
		if not before or before.status != "Pending Appeal":
			frappe.throw(_("This exception is with HR and can no longer be edited."), frappe.PermissionError)

	def on_update(self):
		if self.status == "Approved" and self.attendance_reference and self.hr_approved_out_time:
			self.resolve_attendance_appeal()
		elif self.status == "Rejected" and self.has_value_changed("status") and self.attendance_reference:
			self.mark_absent()
		elif self.status == "Dismissed" and self.has_value_changed("status") and self.attendance_reference:
			self.remove_absence()

	def remove_absence(self):
		"""Cancel the Absent record the engine made. Anything a person entered stays."""
		if not frappe.db.exists("Attendance", self.attendance_reference):
			return
		att = frappe.get_doc("Attendance", self.attendance_reference)
		if att.docstatus != 1 or not att.custom_is_anomaly or att.leave_application:
			return
		att.flags.ignore_permissions = True
		att.cancel()

	def mark_absent(self):
		att = frappe.db.get_value(
			"Attendance", self.attendance_reference, ["docstatus", "status", "leave_application"], as_dict=True
		)
		if not att or att.docstatus != 1 or att.leave_application or att.status == "On Leave":
			return
		frappe.db.set_value("Attendance", self.attendance_reference, {
			"status": "Absent",
			"working_hours": 0,
			"custom_is_anomaly": 0,
		})

	def resolve_attendance_appeal(self):
		if not frappe.db.exists("Attendance", self.attendance_reference):
			return

		att = frappe.get_doc("Attendance", self.attendance_reference)
		if att.docstatus == 2 or att.leave_application or att.status == "On Leave":
			frappe.msgprint(_("Attendance {0} is cancelled or covered by leave, so it was not changed.").format(att.name))
			return
		in_time = get_datetime(
			self.hr_approved_in_time if self.anomaly_reason == MISSING_IN else self.orphan_in_time
		)
		out_time = get_datetime(self.hr_approved_out_time)

		working_hours = time_diff_in_hours(out_time, in_time)
		late_entry, early_exit = late_and_early(self.matched_shift, in_time, out_time)

		# Determine status
		new_status = "Present"
		if working_hours < 4.0 and working_hours > 0:
			new_status = "Half Day"

		# Update Attendance
		if att.docstatus == 1:
			frappe.db.set_value("Attendance", att.name, {
				"status": new_status,
				"in_time": in_time,
				"out_time": out_time,
				"working_hours": round(working_hours, 2),
				"late_entry": late_entry,
				"early_exit": early_exit,
				"custom_is_anomaly": 0
			})
		else:
			att.status = new_status
			att.in_time = in_time
			att.out_time = out_time
			att.working_hours = round(working_hours, 2)
			att.late_entry = late_entry
			att.early_exit = early_exit
			att.custom_is_anomaly = 0
			att.save(ignore_permissions=True)

		frappe.msgprint(_("Attendance {0} updated to {1} with {2:.2f} working hours.").format(att.name, new_status, working_hours))
