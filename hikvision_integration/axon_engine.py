# Copyright (c) 2026, Hikvision Integration and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import (
	get_datetime,
	getdate,
	add_days,
	time_diff_in_hours,
	get_time,
	cint,
	flt
)
from datetime import datetime, timedelta

from hikvision_integration.permissions import only_hr, only_hr_or_payroll_reader

# Used when a sync is requested without a date range.
DEFAULT_SYNC_DAYS = 3

AUTO_CLOSE_PREFIX = "Auto-closed"
HR_DECISION_NOTES = ("Approved as Remote Duty", "Confirmed Unexcused Absence")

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
	if not department:
		return get_all_active_shifts()
		
	for dept_key, shift_list in DEPARTMENT_SHIFT_MATRIX.items():
		if dept_key.lower() in department.lower():
			return shift_list
			
	return get_all_active_shifts()

def get_all_active_shifts():
	return ["Operations Morning Shift", "Operations Afternoon Shift", "Operations Night Shift", "Security Day Shift", "Security Night Shift", "Standard Day Shift"]

def time_to_float_hours(dt):
	"""Convert datetime or string time to float hours from midnight."""
	if isinstance(dt, datetime):
		return dt.hour + (dt.minute / 60.0) + (dt.second / 3600.0)
	elif isinstance(dt, str):
		t_parts = list(map(int, dt.split(':')))
		return t_parts[0] + (t_parts[1] / 60.0) + (t_parts[2] / 3600.0 if len(t_parts) > 2 else 0)
	return 0.0

def score_shift(in_time, out_time, shift_name):
	"""
	Phase 3: Weighted Deviation Scoring Algorithm
	Score = 0.75 * |T_in - S_start| + 0.25 * |T_out - S_end|
	"""
	if not frappe.db.exists("Shift Type", shift_name):
		return 999999.0
		
	shift = frappe.get_doc("Shift Type", shift_name)
	
	t_in_hrs = time_to_float_hours(in_time)
	s_start_hrs = time_to_float_hours(shift.start_time)
	
	in_diff = abs(t_in_hrs - s_start_hrs)
	if in_diff > 12: # Midnight wraparound
		in_diff = 24 - in_diff

	out_diff = 0.0
	if out_time:
		t_out_hrs = time_to_float_hours(out_time)
		s_end_hrs = time_to_float_hours(shift.end_time)
		out_diff = abs(t_out_hrs - s_end_hrs)
		if out_diff > 12:
			out_diff = 24 - out_diff
			
	score = (0.75 * in_diff) + (0.25 * out_diff)
	return score

def lock_best_shift(in_time, out_time, candidate_shifts):
	"""Find candidate shift with lowest deviation score."""
	best_shift = None
	lowest_score = 999999.0

	for s_name in candidate_shifts:
		sc = score_shift(in_time, out_time, s_name)
		if sc < lowest_score:
			lowest_score = sc
			best_shift = s_name

	return best_shift or candidate_shifts[0]

def sessionize_checkins(employee, from_date=None, to_date=None):
	"""
	Phase 1: Chronological Aggregation & 14-Hour Sliding Window Sessionizer
	"""
	filters = {"employee": employee}
	if from_date and to_date:
		filters["time"] = ["between", [f"{from_date} 00:00:00", f"{to_date} 23:59:59"]]

	checkins = frappe.get_all("Employee Checkin",
		filters=filters,
		fields=["name", "time", "log_type"],
		order_by="time asc"
	)

	if not checkins:
		return []

	sessions = []
	i = 0
	n = len(checkins)

	while i < n:
		anchor = checkins[i]
		t_in = get_datetime(anchor["time"])
		
		# 14-hour sliding window boundary
		window_end = t_in + timedelta(hours=14)
		
		t_out = None
		out_log_name = None
		j = i + 1
		
		while j < n:
			curr = checkins[j]
			curr_t = get_datetime(curr["time"])
			
			if curr_t > window_end:
				break # Window expired
				
			# Skip duplicate IN punch within 2 hours of anchor
			if curr["log_type"] == "IN" and (curr_t - t_in).total_seconds() < 7200:
				j += 1
				continue
				
			if curr["log_type"] == "OUT":
				t_out = curr_t
				out_log_name = curr["name"]
				i = j # Advance pointer past this OUT punch
				break
				
			j += 1

		if not t_out:
			# Check if employee has a presence terminal swipe as proof-of-life fallback
			presence_t = find_presence_fallback(employee, t_in, window_end)
			if presence_t:
				t_out = presence_t
				session_type = "PRESENCE_FALLBACK"
			else:
				session_type = "ORPHAN"
		else:
			session_type = "COMPLETE"

		if t_out:
			sessions.append({
				"in_time": t_in,
				"out_time": t_out,
				"in_name": anchor["name"],
				"out_name": out_log_name,
				"type": session_type
			})
		else:
			# Orphaned IN (No gate OUT punch and no presence swipe)
			sessions.append({
				"in_time": t_in,
				"out_time": None,
				"in_name": anchor["name"],
				"out_name": None,
				"type": "ORPHAN"
			})
		i += 1

	return sessions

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

def close_anomaly_for_attendance(attendance_name, out_time):
	"""
	When a real OUT punch later completes a session that was previously flagged,
	close the linked anomaly so it stops blocking payroll. Only the anomaly is
	touched; the Attendance row has already been corrected by the caller.
	"""
	ref = frappe.db.get_value("Attendance", attendance_name, "custom_anomaly_reference")
	if not ref or not out_time:
		return
	row = frappe.db.get_value(
		"Attendance Anomaly", ref, ["status", "orphan_in_time"], as_dict=True
	)
	if not row or row.status not in ("Pending Appeal", "Under HR Review"):
		return
	if get_datetime(out_time) <= get_datetime(row.orphan_in_time):
		return
	frappe.db.set_value("Attendance Anomaly", ref, {
		"status": "Approved",
		"hr_approved_out_time": out_time,
		"employee_justification": "Auto-closed: OUT punch was recorded after this anomaly was raised",
	}, update_modified=False)

def has_hr_decision(employee, attendance_date):
	"""True when a person has already approved or rejected an exception for this day."""
	rows = frappe.get_all("Attendance Anomaly",
		filters={
			"employee": employee,
			"attendance_date": attendance_date,
			"status": ["in", ["Approved", "Rejected"]],
		},
		fields=["employee_justification", "modified_by"],
	)
	for row in rows:
		note = row.employee_justification or ""
		if note.startswith(AUTO_CLOSE_PREFIX):
			continue
		if note in HR_DECISION_NOTES or row.modified_by != "Administrator":
			return True
	return False

def get_protection_reason(employee, attendance_date, records):
	"""
	Why the engine must leave this employee's day alone, or None if it may write.
	The engine only rewrites submitted records that carry punch times; anything
	entered, corrected or cancelled by a person, or tied to leave, is left as is.
	"""
	if records:
		live = [r for r in records if r.docstatus != 2]
		if not live:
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
			if not r.in_time:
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
		fields=["name", "docstatus", "status", "in_time", "leave_application", "attendance_request", "amended_from"],
		order_by="creation desc",
	)
	if get_protection_reason(employee, attendance_date, records):
		return None

	working_hours = 0.0
	late_entry = 0
	early_exit = 0

	if out_time:
		working_hours = time_diff_in_hours(out_time, in_time)
		
		if shift and frappe.db.exists("Shift Type", shift):
			sh_doc = frappe.get_doc("Shift Type", shift)
			
			# Late Entry Check
			st_time = get_time(sh_doc.start_time)
			shift_start_dt = in_time.replace(hour=st_time.hour, minute=st_time.minute, second=st_time.second)
			late_grace = sh_doc.late_entry_grace_period or 0
			if (in_time - shift_start_dt).total_seconds() > (late_grace * 60):
				late_entry = 1

			# Early Exit Check
			et_time = get_time(sh_doc.end_time)
			shift_end_dt = out_time.replace(hour=et_time.hour, minute=et_time.minute, second=et_time.second)
			early_grace = sh_doc.early_exit_grace_period or 0
			if (shift_end_dt - out_time).total_seconds() > (early_grace * 60):
				early_exit = 1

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
		if not is_anomaly and out_time:
			close_anomaly_for_attendance(att_name, out_time)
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
	exists = frappe.db.exists("Shift Assignment", {
		"employee": employee,
		"start_date": attendance_date,
		"shift_type": shift_type,
		"docstatus": 1
	})
	
	if not exists:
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

def create_attendance_anomaly(employee, attendance_date, matched_shift, orphan_in_time, attendance_reference):
	"""Create custom Attendance Anomaly record for HR appeal."""
	existing = frappe.get_all("Attendance Anomaly", filters={"employee": employee, "attendance_date": attendance_date}, fields=["name"])
	if existing:
		return existing[0]["name"]

	anomaly = frappe.get_doc({
		"doctype": "Attendance Anomaly",
		"employee": employee,
		"attendance_date": attendance_date,
		"matched_shift": matched_shift,
		"orphan_in_time": orphan_in_time,
		"anomaly_reason": "Missing OUT Punch",
		"status": "Pending Appeal",
		"attendance_reference": attendance_reference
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
	from_date = str(getdate(from_date) if from_date else add_days(to_date, -DEFAULT_SYNC_DAYS))

	emp_filters = {"status": "Active"}
	if employee:
		emp_filters["name"] = employee

	employees = frappe.get_all("Employee", filters=emp_filters, fields=["name", "employee_name", "department", "company"])
	
	total_processed = 0
	total_protected = 0

	for emp in employees:
		dept = emp["department"]
		candidate_shifts = get_candidate_shifts(dept)
		sessions = sessionize_checkins(emp["name"], from_date, to_date)

		for sess in sessions:
			in_time = sess["in_time"]
			out_time = sess["out_time"]
			att_date = in_time.date()

			locked_shift = lock_best_shift(in_time, out_time, candidate_shifts)

			if sess["type"] == "COMPLETE":
				att_name = create_or_update_attendance(
					employee=emp["name"],
					company=emp["company"],
					attendance_date=att_date,
					status="Present",
					in_time=in_time,
					out_time=out_time,
					shift=locked_shift,
					is_anomaly=0
				)
				if att_name:
					total_processed += 1
				else:
					total_protected += 1
			elif sess["type"] == "ORPHAN":
				# The shift may still be running: only treat an unmatched IN as an
				# orphan once the 14-hour pairing window has closed.
				if frappe.utils.now_datetime() < in_time + timedelta(hours=14):
					continue
				if locked_shift in EXEMPT_SHIFTS:
					auto_out = in_time + timedelta(hours=8)
					att_name = create_or_update_attendance(
						employee=emp["name"],
						company=emp["company"],
						attendance_date=att_date,
						status="Present",
						in_time=in_time,
						out_time=auto_out,
						shift=locked_shift,
						is_anomaly=0
					)
					if att_name:
						total_processed += 1
					else:
						total_protected += 1
				else:
					att_name = create_or_update_attendance(
						employee=emp["name"],
						company=emp["company"],
						attendance_date=att_date,
						status="Absent",
						in_time=in_time,
						out_time=None,
						shift=locked_shift,
						is_anomaly=1
					)
					if not att_name:
						total_protected += 1
						continue

					create_attendance_anomaly(
						employee=emp["name"],
						attendance_date=att_date,
						matched_shift=locked_shift,
						orphan_in_time=in_time,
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
	"""Returns the count of pending anomalies for a given company and date range."""
	only_hr_or_payroll_reader()
	filters = {"status": "Pending Appeal"}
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
def get_anomalies_for_review(company=None, start_date=None, end_date=None):
	"""Returns list of pending anomalies with employee, department, date, in_time."""
	only_hr()
	filters = {"status": ["in", ["Pending Appeal", "Under HR Review"]]}
	if start_date and end_date:
		filters["attendance_date"] = ["between", [start_date, end_date]]

	anomalies = frappe.get_all("Attendance Anomaly",
		filters=filters,
		fields=["name", "employee", "employee_name", "attendance_date", "matched_shift", "orphan_in_time", "anomaly_reason", "status"],
		order_by="attendance_date desc"
	)

	result = []
	for a in anomalies:
		emp_info = frappe.db.get_value("Employee", a["employee"], ["department", "company", "image"], as_dict=True) or {}
		if company and emp_info.get("company") != company:
			continue

		a["department"] = emp_info.get("department", "Operations")
		a["company"] = emp_info.get("company", "")
		a["image"] = emp_info.get("image", "")
		result.append(a)

	return result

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
	for name in anomaly_names:
		if not frappe.db.exists("Attendance Anomaly", name):
			continue

		anom = frappe.get_doc("Attendance Anomaly", name)
		
		if action == "REMOTE_DUTY":
			in_t = get_datetime(anom.orphan_in_time)
			auto_out = in_t + timedelta(hours=8)
			anom.hr_approved_out_time = auto_out
			anom.status = "Approved"
			anom.employee_justification = "Approved as Remote Duty"
			anom.save(ignore_permissions=True)
			updated += 1
		elif action == "UNEXCUSED_ABSENT":
			anom.status = "Rejected"
			anom.employee_justification = "Confirmed Unexcused Absence"
			anom.save(ignore_permissions=True)
			updated += 1
		elif action == "APPROVED":
			if hr_approved_out_time:
				anom.hr_approved_out_time = hr_approved_out_time
			anom.status = "Approved"
			anom.save(ignore_permissions=True)
			updated += 1

	frappe.db.commit()
	return {"updated": updated, "message": f"Successfully resolved {updated} anomalies."}

@frappe.whitelist()
def get_control_center_kpis(company=None, start_date=None, end_date=None):
	"""Returns KPI summary stats for Attendance Control Center Dashboard."""
	only_hr()
	pending_count = get_pending_anomalies_count(company, start_date, end_date)
	
	app_filters = {"status": "Approved"}
	if start_date and end_date:
		app_filters["attendance_date"] = ["between", [start_date, end_date]]
	approved_count = len(frappe.get_all("Attendance Anomaly", filters=app_filters, fields=["name"]))
	
	today_str = datetime.now().strftime("%Y-%m-%d")
	today_swipes = len(frappe.get_all("Employee Checkin", filters={"time": [">=", f"{today_str} 00:00:00"]}, fields=["name"]))

	readiness_status = "LOCKED" if pending_count > 0 else "READY"

	return {
		"today_swipes": today_swipes,
		"pending_anomalies": pending_count,
		"approved_anomalies": approved_count,
		"readiness_status": readiness_status
	}
