"""Records created once on install or upgrade. Later edits made on the site are kept."""

import frappe

from hikvision_integration.review import REVIEWER_ROLE

WORKFLOW_NAME = "Attendance Exception Review"
STATES = {"Pending Appeal": "Warning", "Under HR Review": "Primary", "Approved": "Success", "Rejected": "Danger"}
DISMISSED = "Dismissed"
ACTIONS = ("Send to HR", "Approve", "Reject", "Send Back", "Reopen")
HR = ("HR User", "HR Manager")


def after_install():
	ensure_role()
	ensure_workflow()
	ensure_dismiss()


def ensure_role():
	if not frappe.db.exists("Role", REVIEWER_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": REVIEWER_ROLE, "desk_access": 1}).insert(ignore_permissions=True)


def ensure_dismiss():
	"""Add the "Dismiss" step to the review workflow, keeping any edits made on the site."""
	name = frappe.db.get_value("Workflow", {"document_type": "Attendance Anomaly", "is_active": 1})
	if not name:
		return
	if not frappe.db.exists("Workflow State", DISMISSED):
		frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": DISMISSED}).insert(ignore_permissions=True)
	if not frappe.db.exists("Workflow Action Master", "Dismiss"):
		frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": "Dismiss"}).insert(ignore_permissions=True)

	workflow = frappe.get_doc("Workflow", name)
	if any(row.state == DISMISSED for row in workflow.states):
		return
	workflow.append("states", {"state": DISMISSED, "doc_status": "0", "allow_edit": "HR Manager"})
	for state in ("Pending Appeal", "Under HR Review"):
		for role in HR:
			workflow.append("transitions", {
				"state": state, "action": "Dismiss", "next_state": DISMISSED,
				"allowed": role, "allow_self_approval": 1,
			})
	workflow.save(ignore_permissions=True)


def ensure_workflow():
	if frappe.db.exists("Workflow", {"document_type": "Attendance Anomaly"}):
		return
	for state, style in STATES.items():
		if not frappe.db.exists("Workflow State", state):
			frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": state, "style": style}).insert(ignore_permissions=True)
	for action in ACTIONS:
		if not frappe.db.exists("Workflow Action Master", action):
			frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": action}).insert(ignore_permissions=True)

	states = []
	for state, editors in (
		("Pending Appeal", (REVIEWER_ROLE, *HR)),
		("Under HR Review", HR),
		("Approved", ("HR Manager",)),
		("Rejected", ("HR Manager",)),
	):
		states += [{"state": state, "doc_status": "0", "allow_edit": role} for role in editors]

	transitions = []

	def add(state, action, next_state, roles, condition=None):
		for role in roles:
			transitions.append({
				"state": state, "action": action, "next_state": next_state,
				"allowed": role, "allow_self_approval": 1, "condition": condition,
			})

	add("Pending Appeal", "Send to HR", "Under HR Review", (REVIEWER_ROLE, *HR), "doc.employee_justification")
	add("Pending Appeal", "Approve", "Approved", HR)
	add("Pending Appeal", "Reject", "Rejected", HR)
	add("Under HR Review", "Approve", "Approved", HR)
	add("Under HR Review", "Reject", "Rejected", HR)
	add("Under HR Review", "Send Back", "Pending Appeal", HR, "doc.hr_note")
	add("Approved", "Reopen", "Under HR Review", ("HR Manager",))
	add("Rejected", "Reopen", "Under HR Review", ("HR Manager",))

	frappe.get_doc({
		"doctype": "Workflow",
		"workflow_name": WORKFLOW_NAME,
		"document_type": "Attendance Anomaly",
		"workflow_state_field": "status",
		"is_active": 1,
		"send_email_alert": 0,
		"states": states,
		"transitions": transitions,
	}).insert(ignore_permissions=True)
