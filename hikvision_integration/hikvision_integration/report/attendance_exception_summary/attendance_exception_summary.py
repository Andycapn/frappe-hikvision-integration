import frappe
from frappe import _

STATUS_FIELDS = {
	"Pending Appeal": "awaiting_explanation",
	"Under HR Review": "awaiting_hr",
	"Approved": "approved",
	"Rejected": "rejected",
	"Dismissed": "dismissed",
}


def execute(filters=None):
	filters = frappe._dict(filters or {})
	conditions = {"attendance_date": ["between", [filters.from_date, filters.to_date]]}
	if filters.department:
		conditions["department"] = filters.department

	rows = {}
	for item in frappe.get_list("Attendance Anomaly", filters=conditions, fields=["department", "status"], limit_page_length=0):
		department = item.department or _("No department")
		row = rows.setdefault(department, {"department": department, **dict.fromkeys(STATUS_FIELDS.values(), 0)})
		field = STATUS_FIELDS.get(item.status)
		if field:
			row[field] += 1

	data = sorted(rows.values(), key=lambda r: r["department"])
	for row in data:
		open_count = row["awaiting_explanation"] + row["awaiting_hr"]
		row["payroll"] = _("{0} still open").format(open_count) if open_count else _("Ready")

	columns = [{"fieldname": "department", "label": _("Department"), "fieldtype": "Data", "width": 230}]
	for fieldname, label in (
		("awaiting_explanation", _("Awaiting Explanation")), ("awaiting_hr", _("Awaiting HR")),
		("approved", _("Approved")), ("rejected", _("Rejected")), ("dismissed", _("Dismissed")),
	):
		columns.append({"fieldname": fieldname, "label": label, "fieldtype": "Int", "width": 150})
	columns.append({"fieldname": "payroll", "label": _("Payroll"), "fieldtype": "Data", "width": 140})
	return columns, data
