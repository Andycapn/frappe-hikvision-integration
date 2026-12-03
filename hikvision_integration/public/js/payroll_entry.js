// Warns about unresolved attendance exceptions. It never blocks payroll.
frappe.ui.form.on("Payroll Entry", {
	refresh: warn_about_exceptions,
	company: warn_about_exceptions,
	start_date: warn_about_exceptions,
	end_date: warn_about_exceptions,
});

function warn_about_exceptions(frm) {
	const { company, start_date, end_date } = frm.doc;
	if (!company || !start_date || !end_date) return;

	frappe.call({
		method: "hikvision_integration.axon_engine.get_pending_anomalies_count",
		args: { company, start_date, end_date },
		callback(r) {
			frm.dashboard.clear_headline();
			if (!r.message) return;
			frm.dashboard.set_headline_alert(
				__("{0} attendance exceptions in this period are still unresolved. Review them before creating salary slips.", [r.message]),
				"orange"
			);
			frm.add_custom_button(__("Attendance Exceptions"), () =>
				frappe.set_route("List", "Attendance Anomaly", {
					status: ["in", ["Pending Appeal", "Under HR Review"]],
					attendance_date: ["between", [start_date, end_date]],
				})
			);
		},
	});
}
