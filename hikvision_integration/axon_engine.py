# Copyright (c) 2026, Hikvision Integration and contributors
# For license information, please see license.txt

from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	cint,
	get_datetime,
	getdate,
	time_diff_in_hours,
)

from hikvision_integration import pairing
from hikvision_integration.permissions import only_hr, only_hr_or_payroll_reader

# Used when a sync is requested without a date range.
DEFAULT_SYNC_DAYS = 3
# Punches read before the range, to learn each person's usual hours and so the
# first day is never cut off from the evening before it.
HISTORY_DAYS = 30

MISSING_OUT = "Missing OUT Punch"
MISSING_IN = "Missing IN Punch"

AUTO_CLOSE_PREFIX = "Auto-closed"
PRESENT_NOTE = "Marked present on Attendance Review"
ABSENT_NOTE = "Confirmed Unexcused Absence"
HR_DECISION_NOTES = ("Approved as Remote Duty", ABSENT_NOTE, PRESENT_NOTE)

DEPARTMENT_SHIFT_MATRIX = {
	"Security": ["Security Day Shift", "Security Night Shift"],
	"Gardeners": ["Standard Day Shift"],
	"Housekeeping & Laundry": ["Standard Day Shift", "Operations Morning Shift", "Operations Afternoon Shift"],
	"Administration": ["Standard Day Shift"],
	"Finance": ["Standard Day Shift"],
	"Maintenance": ["Standard Day Shift"],
	"Food & Beverages": ["Operations Morning Shift", "Operations Afternoon Shift", "Operations Night Shift"],
	"Kitchen": ["Operations Morning Shift", "Operations Afternoon Shift", "Operations Night Shift"],
	"Front Office": ["Operations Morning Shift", "Operations Afternoon Shift", "Operations Night Shift"],
	"Transport & Logistics": ["Operations Morning Shift", "Operations Afternoon Shift", "Operations Night Shift"],
	"Game": ["Operations Morning Shift", "Operations Afternoon Shift", "Operations Night Shift"]
}

EXEMPT_SHIFTS = ["Field / On Duty"]

def setup_custom_fields():
	"""Ensure custom fields exist on Attendance DocType."""
	custom_fields = {
		"Attendance": [
			{
				"fieldname": "custom_is_anomaly",
				"fieldtype": "Check",
				"label": "Is Anomaly",
				"default": 0,
				"read_only": 1,
				"allow_on_submit": 1,
				"insert_after": "status"
			},
			{
				"fieldname": "custom_anomaly_reference",
				"fieldtype": "Link",
				"options": "Attendance Anomaly",
				"label": "Anomaly Reference",
				"read_only": 1,
				"allow_on_submit": 1,
				"insert_after": "custom_is_anomaly"
			}
		]
	}
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
	create_custom_fields(custom_fields)

def ensure_custom_fields():
	"""Create the Attendance fields only when missing, so a sync run by HR never edits them."""
	for fieldname in ("custom_is_anomaly", "custom_anomaly_reference"):
		if not frappe.db.exists("Custom Field", {"dt": "Attendance", "fieldname": fieldname}):
			setup_custom_fields()
			return

def get_candidate_shifts(department):
	"""Phase 2: Return authorized candidate shifts for department."""
	if department:
		for dept_key, shift_list in get_department_shift_matrix().items():
			if dept_key.lower() in department.lower():
				return shift_list

	# Unlisted departments are never put on a security shift.
	return [s for s in get_all_active_shifts() if not s.startswith("Security")]

def get_department_shift_matrix():
	"""The matrix from Biometric Attendance Settings, or the built-in one when empty."""
	matrix = {}
	for row in frappe.get_cached_doc("Biometric Attendance Settings").department_shifts:
		matrix.setdefault(row.department_keyword.strip(), []).append(row.shift_type)
	return matrix or DEPARTMENT_SHIFT_MATRIX

def get_sync_days():
	return cint(frappe.db.get_single_value("Biometric Attendance Settings", "sync_days")) or DEFAULT_SYNC_DAYS

def get_all_active_shifts():
	return ["Operations Morning Shift", "Operations Afternoon Shift", "Operations Night Shift", "Security Day Shift", "Security Night Shift", "Standard Day Shift"]

def score_shift(in_time, out_time, shift_name):
	"""
	Phase 3: Weighted Deviation Scoring Algorithm
	Score = 0.75 * |T_in - S_start| + 0.25 * |T_out - S_end|
	With one punch missing, the other side decides alone.
	"""
	times = frappe.db.get_value("Shift Type", shift_name, ["start_time", "end_time"], as_dict=True)
	if not times:
		return 999999.0

	in_diff = pairing.clock_gap(in_time, times.start_time) if in_time else None
	out_diff = pairing.clock_gap(out_time, times.end_time) if out_time else None
	if in_diff is None:
		return out_diff
	if out_diff is None:
		return in_diff
	return (0.75 * in_diff) + (0.25 * out_diff)

def lock_best_shift(in_time, out_time, candidate_shifts):
	"""Find candidate shift with lowest deviation score."""
	return min(candidate_shifts, key=lambda name: score_shift(in_time, out_time, name))

def sessionize_checkins(employee, from_date, to_date):
	"""
	Phase 1: pair punches into sessions, keeping those that started in the range.
	Punches outside the range are read too, so no shift is cut at either end.
	"""
	checkins = frappe.get_all("Employee Checkin",
		filters={"employee": employee, "time": ["between", [
			f"{add_days(from_date, -HISTORY_DAYS)} 00:00:00", f"{add_days(to_date, 1)} 23:59:59",
		]]},
		fields=["name", "time", "log_type"],
		order_by="time asc",
	)
	for row in checkins:
		row["time"] = get_datetime(row["time"])

	first, last = getdate(from_date), getdate(to_date)
	return [s for s in pairing.build_sessions(checkins) if first <= s["date"] <= last]

def late_and_early(shift, in_time, out_time):
	"""(late_entry, early_exit) against the shift, including shifts over midnight."""
	if not shift or not in_time or not out_time or not frappe.db.exists("Shift Type", shift):
		return 0, 0
	doc = frappe.get_cached_doc("Shift Type", shift)
	start = pairing.nearest_occurrence(in_time, doc.start_time)
	end = pairing.nearest_occurrence(out_time, doc.end_time)
	late = (in_time - start).total_seconds() > cint(doc.late_entry_grace_period) * 60
	early = (end - out_time).total_seconds() > cint(doc.early_exit_grace_period) * 60
	return cint(late), cint(early)

def find_presence_fallback(employee, t_in, window_end):
	"""Find latest presence swipe (processed = 2) for employee within 14h window."""
	emp_id = frappe.db.get_value("Employee", employee, "attendance_device_id") or employee
	events = frappe.get_all("Hikvision Event",
		filters={
			"employee_no": ["in", [employee, emp_id]],
			"event_time": ["between", [t_in, window_end]],
			"processed": 2
		},
		fields=["event_time"],
		order_by="event_time desc",
		limit=1
	)
	if events:
		pt = get_datetime(events[0]["event_time"])
		if (pt - t_in).total_seconds() >= 3600:
			return pt
	return None

def close_anomaly_for_attendance(attendance_name, in_time, out_time):
	"""
	When later punches complete a session that was previously flagged, close the
	linked anomaly. Only the anomaly is touched; the caller corrects Attendance.
	"""
	ref = frappe.db.get_value("Attendance", attendance_name, "custom_anomaly_reference")
	if not ref or not in_time or not out_time:
		return
	row = frappe.db.get_value(
		"Attendance Anomaly", ref,
		["status", "anomaly_reason", "orphan_in_time", "employee_justification"], as_dict=True
	)
	if not row or row.status not in ("Pending Appeal", "Under HR Review"):
		return
	# The flagged punch has to be part of the session that replaces it.
	if not get_datetime(in_time) <= get_datetime(row.orphan_in_time) <= get_datetime(out_time):
		return
	note = f"{AUTO_CLOSE_PREFIX}: the missing punch was recorded after this anomaly was raised"
	values = {
		"status": "Approved",
		"hr_approved_out_time": out_time,
		"employee_justification": row.employee_justification or note,
		"hr_note": note,
	}
	if row.anomaly_reason == MISSING_IN:
		values["hr_approved_in_time"] = in_time
	frappe.db.set_value("Attendance Anomaly", ref, values, update_modified=False)

def has_hr_decision(employee, attendance_date):
	"""True when a person has already approved or rejected an exception for this day."""
	rows = frappe.get_all("Attendance Anomaly",
		filters={
			"employee": employee,
			"attendance_date": attendance_date,
			"status": ["in", ["Approved", "Rejected"]],
		},
		fields=["employee_justification", "hr_note", "modified_by"],
	)
	for row in rows:
		note = row.employee_justification or ""
		if note.startswith(AUTO_CLOSE_PREFIX) or (row.hr_note or "").startswith(AUTO_CLOSE_PREFIX):
			continue
		if note in HR_DECISION_NOTES or row.hr_note in HR_DECISION_NOTES or row.modified_by != "Administrator":
			return True
	return False

def is_dismissed(employee, attendance_date):
	"""HR has said the one-sided punches for this day are not an absence."""
	return bool(frappe.db.exists("Attendance Anomaly",
		{"employee": employee, "attendance_date": attendance_date, "status": "Dismissed"}))

def get_protection_reason(employee, attendance_date, records):
	"""
	Why the engine must leave this employee's day alone, or None if it may write.
	The engine only rewrites submitted records that carry punch times; anything
	entered, corrected or cancelled by a person, or tied to leave, is left as is.
	"""
	if records:
		live = [r for r in records if r.docstatus != 2]
		# A dismissed absence was cancelled to make way for real punches.
		if not live and not is_dismissed(employee, attendance_date):
			return "cancelled"
		for r in live:
			if r.docstatus == 0:
				return "draft"
			if r.leave_application or r.status == "On Leave":
				return "leave"
			if r.attendance_request or r.status == "Work From Home":
				return "attendance request"
			if r.amended_from:
				return "amended"
			# An engine record flagged for a missing IN has no IN time yet.
			if not r.in_time and not r.custom_is_anomaly:
				return "manual entry"
	if has_hr_decision(employee, attendance_date):
		return "HR decision"
	return None

def create_or_update_attendance(employee, company, attendance_date, status, in_time, out_time, shift, is_anomaly=0):
	"""
	Generate or update Attendance document and ensure Shift Assignment exists for reports.
	Returns None, without changing anything, when the day is protected.
	"""
	records = frappe.get_all("Attendance",
		filters={"employee": employee, "attendance_date": attendance_date},
		fields=["name", "docstatus", "status", "in_time", "out_time", "custom_is_anomaly",
			"leave_application", "attendance_request", "amended_from"],
		order_by="creation desc",
	)
	if get_protection_reason(employee, attendance_date, records):
		return None

	# A lone punch never downgrades a day already worked out from both punches.
	if is_anomaly and any(r.docstatus == 1 and r.in_time and r.out_time and not r.custom_is_anomaly for r in records):
		return None

	working_hours = time_diff_in_hours(out_time, in_time) if in_time and out_time else 0.0
	late_entry, early_exit = late_and_early(shift, in_time, out_time)

	# Ensure single-day Shift Assignment exists so standard Shift Attendance Report INNER JOIN succeeds
	if shift:
		ensure_shift_assignment(employee, company, attendance_date, shift)

	existing = [r for r in records if r.docstatus == 1]

	if existing:
		att_name = existing[0]["name"]
		
		frappe.db.set_value("Attendance", att_name, {
			"status": status,
			"in_time": in_time,
			"out_time": out_time,
			"shift": shift,
			"working_hours": round(working_hours, 2),
			"late_entry": late_entry,
			"early_exit": early_exit,
			"custom_is_anomaly": is_anomaly,
		})
		if not is_anomaly:
			close_anomaly_for_attendance(att_name, in_time, out_time)
		return att_name
	else:
		att = frappe.get_doc({
			"doctype": "Attendance",
			"employee": employee,
			"company": company,
			"attendance_date": attendance_date,
			"status": status,
			"in_time": in_time,
			"out_time": out_time,
			"shift": shift,
			"working_hours": round(working_hours, 2),
			"late_entry": late_entry,
			"early_exit": early_exit,
			"custom_is_anomaly": is_anomaly,
			"docstatus": 1
		})
		att.insert(ignore_permissions=True)
		return att.name

def ensure_shift_assignment(employee, company, attendance_date, shift_type):
	"""Ensure single-day active Shift Assignment exists for report compatibility."""
	day = {"employee": employee, "start_date": attendance_date, "end_date": attendance_date, "docstatus": 1}
	if frappe.db.exists("Shift Assignment", {**day, "shift_type": shift_type}):
		return

	# Correct the one the engine made earlier rather than adding a second.
	own = frappe.db.get_value("Shift Assignment", {**day, "owner": "Administrator"})
	if own:
		frappe.db.set_value("Shift Assignment", own, "shift_type", shift_type)
		return

	try:
		sa = frappe.get_doc({
			"doctype": "Shift Assignment",
			"employee": employee,
			"company": company,
			"shift_type": shift_type,
			"start_date": attendance_date,
			"end_date": attendance_date,
			"status": "Active",
			"docstatus": 1
		})
		sa.insert(ignore_permissions=True)
	except Exception:
		pass

def create_attendance_anomaly(employee, attendance_date, matched_shift, punch_time, reason, attendance_reference):
	"""Create custom Attendance Anomaly record for HR appeal."""
	values = {"matched_shift": matched_shift, "orphan_in_time": punch_time, "anomaly_reason": reason}
	existing = frappe.get_all("Attendance Anomaly",
		filters={"employee": employee, "attendance_date": attendance_date},
		fields=["name", "status", "employee_justification"])
	if existing:
		row = existing[0]
		# Keep an untouched exception in step with what the punches now show.
		if row.status == "Pending Appeal" and not row.employee_justification:
			frappe.db.set_value("Attendance Anomaly", row.name, values, update_modified=False)
		return row.name

	anomaly = frappe.get_doc({
		"doctype": "Attendance Anomaly",
		"employee": employee,
		"attendance_date": attendance_date,
		"status": "Pending Appeal",
		"attendance_reference": attendance_reference,
		**values,
	})
	anomaly.insert(ignore_permissions=True)

	# Link back to Attendance record
	frappe.db.set_value("Attendance", attendance_reference, "custom_anomaly_reference", anomaly.name)
	return anomaly.name

@frappe.whitelist()
def process_axon_attendance(from_date=None, to_date=None, employee=None):
	"""Run the engine on request. Limited to HR."""
	only_hr()
	return run_axon_attendance(from_date=from_date, to_date=to_date, employee=employee)

def run_axon_attendance(from_date=None, to_date=None, employee=None):
	"""
	Main Entry Point for Axon Dynamic Attendance Engine.
	Not whitelisted: used by the scheduler and by process_axon_attendance.
	"""
	ensure_custom_fields()

	# Never reprocess all history by accident.
	to_date = str(getdate(to_date))
	from_date = str(getdate(from_date) if from_date else add_days(to_date, -get_sync_days()))

	emp_filters = {"status": "Active"}
	if employee:
		emp_filters["name"] = employee

	employees = frappe.get_all("Employee", filters=emp_filters, fields=["name", "employee_name", "department", "company"])
	
	total_processed = 0
	total_protected = 0

	now = frappe.utils.now_datetime()

	for emp in employees:
		sessions = sessionize_checkins(emp["name"], from_date, to_date)
		if not sessions:
			continue
		candidate_shifts = get_candidate_shifts(emp["department"])

		for sess in sessions:
			in_time = sess["in_time"]
			out_time = sess["out_time"]
			att_date = sess["date"]
			complete = sess["type"] == "COMPLETE"

			# One-sided days wait until the other punch can no longer arrive.
			if not complete and not pairing.ready_to_raise(sess, now):
				continue
			if not complete and is_dismissed(emp["name"], att_date):
				continue
			# A presence terminal swipe shows they were there: leave the day alone.
			if sess["type"] == "MISSING_OUT" and find_presence_fallback(emp["name"], in_time, in_time + pairing.PAIR_WINDOW):
				continue

			locked_shift = lock_best_shift(in_time, out_time, candidate_shifts)

			if not complete and locked_shift in EXEMPT_SHIFTS:
				in_time = in_time or out_time - timedelta(hours=8)
				out_time = out_time or in_time + timedelta(hours=8)
				complete = True

			att_name = create_or_update_attendance(
				employee=emp["name"],
				company=emp["company"],
				attendance_date=att_date,
				status="Present" if complete else "Absent",
				in_time=in_time,
				out_time=out_time,
				shift=locked_shift,
				is_anomaly=0 if complete else 1
			)
			if not att_name:
				total_protected += 1
				continue

			if not complete:
				create_attendance_anomaly(
					employee=emp["name"],
					attendance_date=att_date,
					matched_shift=locked_shift,
					punch_time=in_time or out_time,
					reason=MISSING_OUT if in_time else MISSING_IN,
					attendance_reference=att_name
				)
			total_processed += 1

	frappe.db.commit()
	return (
		f"Axon Engine processed {total_processed} attendance sessions from {from_date} to {to_date}. "
		f"{total_protected} left unchanged (leave, manual entries or HR decisions)."
	)

def scheduled_axon_attendance():
	"""Hourly job: only re-evaluate the last few days instead of all history."""
	return run_axon_attendance()

@frappe.whitelist()
def get_pending_anomalies_count(company=None, start_date=None, end_date=None):
	"""Returns the count of unresolved exceptions for a given company and date range."""
	only_hr_or_payroll_reader()
	filters = {"status": ["in", ["Pending Appeal", "Under HR Review"]]}
	if start_date and end_date:
		filters["attendance_date"] = ["between", [start_date, end_date]]
		
	anomalies = frappe.get_all("Attendance Anomaly", filters=filters, fields=["name", "employee"])
	
	if company:
		valid_count = 0
		for a in anomalies:
			emp_comp = frappe.db.get_value("Employee", a["employee"], "company")
			if not company or emp_comp == company:
				valid_count += 1
		return valid_count
		
	return len(anomalies)

@frappe.whitelist()
def resolve_anomaly_batch(anomaly_names, action, hr_approved_out_time=None):
	"""
	Batch resolves anomalies:
	action can be 'REMOTE_DUTY' (8h Present), 'UNEXCUSED_ABSENT' (Absent), or 'APPROVED'
	"""
	only_hr()
	if action not in ("REMOTE_DUTY", "UNEXCUSED_ABSENT", "APPROVED"):
		frappe.throw(_("Unknown action: {0}").format(action))
	if isinstance(anomaly_names, str):
		import json
		anomaly_names = json.loads(anomaly_names)

	updated = 0
	skipped = 0
	for name in anomaly_names:
		if not frappe.db.exists("Attendance Anomaly", name):
			continue

		anom = frappe.get_doc("Attendance Anomaly", name)
		# Decided exceptions have to be reopened through the workflow first.
		if anom.status not in ("Pending Appeal", "Under HR Review"):
			skipped += 1
			continue

		missing_in = anom.anomaly_reason == MISSING_IN
		if action == "REMOTE_DUTY":
			punch = get_datetime(anom.orphan_in_time)
			if missing_in:
				anom.hr_approved_in_time = punch - timedelta(hours=8)
			else:
				anom.hr_approved_out_time = punch + timedelta(hours=8)
			anom.status = "Approved"
			anom.hr_note = "Approved as Remote Duty"
		elif action == "UNEXCUSED_ABSENT":
			anom.status = "Rejected"
			anom.hr_note = "Confirmed Unexcused Absence"
		else:
			# One OUT time cannot stand in for a missing IN.
			if hr_approved_out_time and not missing_in:
				anom.hr_approved_out_time = hr_approved_out_time
			anom.status = "Approved"
		anom.save(ignore_permissions=True)
		updated += 1

	frappe.db.commit()
	message = _("Resolved {0} exceptions.").format(updated)
	if skipped:
		message += " " + _("{0} were already decided and left as they were.").format(skipped)
	return {"updated": updated, "skipped": skipped, "message": message}
