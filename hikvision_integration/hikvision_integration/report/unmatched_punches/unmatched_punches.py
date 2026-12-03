import frappe
from frappe import _
from frappe.utils import add_days, getdate


def execute(filters=None):
	filters = frappe._dict(filters or {})
	to_date = getdate(filters.to_date)
	from_date = getdate(filters.from_date or add_days(to_date, -30))
	events = frappe.get_all(
		"Hikvision Event",
		filters={"processed": -1, "event_time": ["between", [f"{from_date} 00:00:00", f"{to_date} 23:59:59"]]},
		fields=["employee_no", "employee_name", "device_serial", "event_time"],
		order_by="event_time asc",
	)

	groups = {}
	for event in events:
		row = groups.setdefault(event.employee_no or "", frappe._dict(
			employee_no=event.employee_no, terminal_name=event.employee_name, punches=0,
			first_seen=event.event_time, devices=set(),
		))
		row.punches += 1
		row.last_seen = event.event_time
		row.terminal_name = event.employee_name or row.terminal_name
		row.devices.add(event.device_serial or "")

	linked = {}
	by_name = {}
	for emp in frappe.get_all("Employee", filters={"status": "Active"}, fields=["name", "employee_name", "attendance_device_id"]):
		if emp.attendance_device_id:
			linked[emp.attendance_device_id] = emp.name
		by_name.setdefault(_name_key(emp.employee_name), []).append(emp.name)

	data = []
	for number, row in groups.items():
		row.devices = ", ".join(sorted(d for d in row.devices if d))
		if number in linked:
			row.employee = linked[number]
			row.next_step = _("Now linked: use Retry Failed Events on the event list")
		else:
			matches = by_name.get(_name_key(row.terminal_name), []) if row.terminal_name else []
			if len(matches) == 1:
				row.employee = matches[0]
				row.next_step = _("Check, then set this terminal ID on the employee")
			else:
				row.next_step = _("Find the employee and set this terminal ID on them")
		data.append(row)
	data.sort(key=lambda r: r.punches, reverse=True)

	columns = [
		{"fieldname": "employee_no", "label": _("Terminal ID"), "fieldtype": "Data", "width": 110},
		{"fieldname": "terminal_name", "label": _("Name on Terminal"), "fieldtype": "Data", "width": 180},
		{"fieldname": "punches", "label": _("Punches"), "fieldtype": "Int", "width": 90},
		{"fieldname": "first_seen", "label": _("First Seen"), "fieldtype": "Datetime", "width": 160},
		{"fieldname": "last_seen", "label": _("Last Seen"), "fieldtype": "Datetime", "width": 160},
		{"fieldname": "employee", "label": _("Likely Employee"), "fieldtype": "Link", "options": "Employee", "width": 150},
		{"fieldname": "next_step", "label": _("Next Step"), "fieldtype": "Data", "width": 330},
		{"fieldname": "devices", "label": _("Devices"), "fieldtype": "Data", "width": 150},
	]
	return columns, data


def _name_key(name):
	return " ".join(sorted((name or "").lower().split()))
