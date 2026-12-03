import frappe
from frappe import _
from frappe.model.document import Document


class BiometricAttendanceSettings(Document):
	def validate(self):
		missing = sorted({
			row.user for row in self.department_reviewers
			if "Attendance Reviewer" not in frappe.get_roles(row.user)
		})
		if missing:
			frappe.msgprint(
				_("These users still need the role Attendance Reviewer: {0}").format(", ".join(missing)),
				indicator="orange",
			)
