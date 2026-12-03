"""Role checks shared by the whitelisted methods in this app."""

import frappe
from frappe import _

HR_ROLES = ("System Manager", "HR Manager", "HR User")
HR_ADMIN_ROLES = ("System Manager", "HR Manager")


def only_hr():
	frappe.only_for(HR_ROLES)


def only_hr_or_payroll_reader():
	"""HR staff, plus anyone who can already open Payroll Entry."""
	if set(HR_ROLES) & set(frappe.get_roles()):
		return
	if frappe.has_permission("Payroll Entry", "read"):
		return
	frappe.throw(_("You are not permitted to view attendance exceptions."), frappe.PermissionError)
