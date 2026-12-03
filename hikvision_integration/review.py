"""Who may see and edit which attendance exceptions."""

import frappe

from hikvision_integration.permissions import HR_ROLES

REVIEWER_ROLE = "Attendance Reviewer"


def is_hr(user=None):
	return bool(set(HR_ROLES) & set(frappe.get_roles(user or frappe.session.user)))


def reviewer_departments(user=None):
	return frappe.get_all(
		"Attendance Department Reviewer",
		filters={"user": user or frappe.session.user, "parenttype": "Biometric Attendance Settings"},
		pluck="department",
	)


def get_permission_query_conditions(user=None):
	user = user or frappe.session.user
	if is_hr(user):
		return ""
	departments = reviewer_departments(user)
	if not departments:
		return "1=0"
	values = ", ".join(frappe.db.escape(d) for d in departments)
	return f"`tabAttendance Anomaly`.`department` in ({values})"


def has_permission(doc, ptype=None, user=None):
	user = user or frappe.session.user
	if is_hr(user):
		return True
	return bool(doc.department) and doc.department in reviewer_departments(user)
