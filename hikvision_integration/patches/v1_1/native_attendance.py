import frappe

from hikvision_integration.install import after_install


def execute():
	frappe.db.sql("""
		update `tabAttendance Anomaly` a
		inner join `tabEmployee` e on e.name = a.employee
		set a.department = e.department
		where ifnull(a.department, '') = ''
	""")
	after_install()
