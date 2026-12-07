"""Data and decisions for the Attendance Review page. HR only."""

from datetime import datetime, timedelta
from statistics import median

import frappe
from frappe import _
from frappe.model.workflow import apply_workflow
from frappe.utils import add_days, cint, get_datetime, getdate

from hikvision_integration import pairing
from hikvision_integration.axon_engine import ABSENT_NOTE, HISTORY_DAYS, MISSING_IN, MISSING_OUT, PRESENT_NOTE
from hikvision_integration.permissions import only_hr

OPEN_STATUSES = ("Pending Appeal", "Under HR Review")
DEFAULT_NOT_REAL_NOTE = "Not a real absence"
MAX_AT_ONCE = 500


@frappe.whitelist()
def get_queue(department=None, date=None, order="desc", start=0, page_length=20, missing=None):
	only_hr()
	filters = {"status": ["in", OPEN_STATUSES]}
	if department:
		filters["department"] = department
	if date:
		filters["attendance_date"] = getdate(date)
	if missing in ("in", "out"):
		filters["anomaly_reason"] = MISSING_IN if missing == "in" else MISSING_OUT
	direction = "asc" if order == "asc" else "desc"

	rows = frappe.get_all(
		"Attendance Anomaly",
		filters=filters,
		fields=["name", "employee", "employee_name", "department", "attendance_date", "matched_shift",
			"anomaly_reason", "orphan_in_time", "employee_justification", "attendance_reference"],
		order_by=f"attendance_date {direction}, employee_name asc",
		limit_start=cint(start),
		limit_page_length=min(cint(page_length) or 20, MAX_AT_ONCE),
	)
	departments = frappe.get_all(
		"Attendance Anomaly", filters={"status": ["in", OPEN_STATUSES]}, pluck="department", distinct=True
	)
	return {
		"total": frappe.db.count("Attendance Anomaly", filters),
		"departments": sorted(d for d in departments if d),
		"cases": [build_case(row) for row in rows],
	}


def build_case(row):
	punch = get_datetime(row.orphan_in_time)
	day = getdate(row.attendance_date)
	missing_in = row.anomaly_reason == MISSING_IN

	punches = frappe.get_all(
		"Employee Checkin",
		filters={"employee": row.employee, "time": ["between", [
			f"{add_days(day, -HISTORY_DAYS)} 00:00:00", f"{add_days(day, 2)} 23:59:59",
		]]},
		fields=["name", "time", "log_type"],
		order_by="time asc",
	)
	for item in punches:
		item["time"] = get_datetime(item["time"])
	sessions = pairing.build_sessions(punches)
	suggestion, source = suggest_time(punch, missing_in, pairing.work_history(punches), row.matched_shift)

	return {
		"name": row.name,
		"employee": row.employee,
		"employee_name": row.employee_name,
		"department": row.department,
		"date": str(day),
		"shift": row.matched_shift,
		"missing": "in" if missing_in else "out",
		"punch": str(punch),
		"explanation": row.employee_justification,
		"days": [describe_day(day + timedelta(days=offset), sessions, offset, punch, missing_in) for offset in (-1, 0, 1)],
		"suggestion": suggestion.strftime("%H:%M"),
		"suggestion_source": source,
		"warning": find_warning(row, punch, day, sessions),
	}


def describe_day(day, sessions, offset, punch, missing_in):
	"""What the punches show for one day, as (from, to) clock times."""
	if offset == 0:
		clock = punch.strftime("%H:%M")
		return {"date": str(day), "from": None if missing_in else clock, "to": clock if missing_in else None, "flagged": 1}
	session = next((s for s in sessions if s["date"] == day), None)
	if not session:
		return {"date": str(day), "from": None, "to": None, "empty": 1}
	return {
		"date": str(day),
		"from": session["in_time"].strftime("%H:%M") if session["in_time"] else None,
		"to": session["out_time"].strftime("%H:%M") if session["out_time"] else None,
	}


def suggest_time(punch, missing_in, history, shift):
	"""A starting value for the missing punch: usual hours first, then the shift."""
	side = 1 if missing_in else 0
	lengths = [
		(end - start).total_seconds()
		for start, end in history
		if pairing.clock_gap(punch, (start, end)[side]) <= pairing.PATTERN_TOLERANCE_HOURS
	]
	if lengths:
		length = timedelta(seconds=median(lengths))
		return (punch - length if missing_in else punch + length), "usual hours"
	times = frappe.db.get_value("Shift Type", shift, ["start_time", "end_time"], as_dict=True) if shift else None
	if times:
		return resolve_time(punch, times.start_time if missing_in else times.end_time, missing_in), "shift time"
	return (punch - timedelta(hours=8) if missing_in else punch + timedelta(hours=8)), "8 hours"


def find_warning(row, punch, day, sessions):
	"""Tell HR when the punches no longer support this exception."""
	for session in sessions:
		if session["type"] == "COMPLETE" and session["in_time"] <= punch <= session["out_time"]:
			span = f"{session['in_time']:%d %b %H:%M} to {session['out_time']:%d %b %H:%M}"
			if session["date"] == day:
				return _("A full shift is now recorded: {0}.").format(span)
			return _("This punch belongs to another shift: {0}. Probably not a real absence.").format(span)
	if row.attendance_reference:
		att = frappe.db.get_value(
			"Attendance", row.attendance_reference, ["docstatus", "status", "leave_application"], as_dict=True
		)
		if att and (att.docstatus == 2 or att.leave_application or att.status == "On Leave"):
			return _("The attendance record is cancelled or covered by leave.")
	return None


def resolve_time(punch, clock, before):
	"""The datetime with this time of day just before, or just after, the punch."""
	midnight = datetime.combine(punch.date(), datetime.min.time())
	candidate = midnight + timedelta(hours=pairing.clock_hours(clock))
	if before:
		return candidate if candidate < punch else candidate - timedelta(days=1)
	return candidate if candidate > punch else candidate + timedelta(days=1)


@frappe.whitelist(methods=["POST"])
def decide(name, action, time=None, note=None):
	"""action is "present", "absent" or "not_real". Goes through the review workflow."""
	only_hr()
	if action not in ("present", "absent", "not_real"):
		frappe.throw(_("Unknown action: {0}").format(action))
	doc = frappe.get_doc("Attendance Anomaly", name, for_update=True)
	if doc.status not in OPEN_STATUSES:
		frappe.throw(_("This case was already decided."))

	if action == "present":
		if not time:
			frappe.throw(_("Enter the missing time first."))
		missing_in = doc.anomaly_reason == MISSING_IN
		punch = get_datetime(doc.orphan_in_time)
		value = resolve_time(punch, time, before=missing_in)
		if abs(value - punch) > pairing.PAIR_WINDOW:
			frappe.throw(_("That would be a shift of more than 16 hours. Check the time."))
		doc.set("hr_approved_in_time" if missing_in else "hr_approved_out_time", value)
		note = note or PRESENT_NOTE
		workflow_action = "Approve"
	elif action == "absent":
		note = note or ABSENT_NOTE
		workflow_action = "Reject"
	else:
		note = note or DEFAULT_NOT_REAL_NOTE
		workflow_action = "Dismiss"

	doc.hr_note = note
	doc.save()
	apply_workflow(doc, workflow_action)
	# The page shows its own short notice instead of a pop-up for each case.
	frappe.clear_messages()
	return {"name": doc.name, "attendance": attendance_summary(doc.attendance_reference)}


@frappe.whitelist(methods=["POST"])
def decide_many(action, cases, note=None):
	"""The same decision for several cases. Each case is {"name": ..., "time": "HH:MM"}.

	A case that cannot be decided is reported and left open; the others still go through.
	"""
	only_hr()
	cases = frappe.parse_json(cases)
	if len(cases) > MAX_AT_ONCE:
		frappe.throw(_("Decide at most {0} cases at once.").format(MAX_AT_ONCE))

	done, failed = [], []
	for case in cases:
		frappe.db.savepoint("review_case")
		try:
			decide(case.get("name"), action, time=case.get("time"), note=note)
			done.append(case.get("name"))
		except frappe.ValidationError as error:
			frappe.db.rollback(save_point="review_case")
			frappe.clear_messages()
			failed.append({"name": case.get("name"), "reason": str(error)})
	return {"done": done, "failed": failed}


def attendance_summary(name):
	att = name and frappe.db.get_value("Attendance", name, ["status", "docstatus", "working_hours"], as_dict=True)
	if not att:
		return _("no attendance record")
	if att.docstatus == 2:
		return _("absence removed")
	if att.working_hours:
		return _("{0}, {1} h").format(_(att.status), round(att.working_hours, 1))
	return _(att.status)
