frappe.listview_settings["Hikvision Event"] = {
	add_fields: ["processed"],
	get_indicator(doc) {
		if (doc.processed === 1) return [__("Checked in"), "green", "processed,=,1"];
		if (doc.processed === 2) return [__("Presence only"), "blue", "processed,=,2"];
		if (doc.processed === -1) return [__("Failed"), "red", "processed,=,-1"];
		return [__("Pending"), "orange", "processed,=,0"];
	},
	onload(listview) {
		if (!frappe.user.has_role("System Manager") && !frappe.user.has_role("HR Manager")) return;

		listview.page.add_menu_item(__("Process Unprocessed Events"), () => {
			frappe.call({
				method: "hikvision_integration.api.enqueue_process_unprocessed_events",
				callback: () => frappe.show_alert({ message: __("Processing queued"), indicator: "green" }),
			});
		});

		listview.page.add_menu_item(__("Retry Failed Events (from date)"), () => {
			frappe.prompt(
				[{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1,
				   default: frappe.datetime.month_start() }],
				(v) => frappe.call({
					method: "hikvision_integration.api.enqueue_retry_failed_events",
					args: { from_date: v.from_date },
					freeze: true,
					callback: (r) => frappe.msgprint(__("{0} failed events re-queued.", [(r.message || {}).requeued || 0])),
				}),
				__("Retry failed events whose device ID now matches an employee"),
				__("Retry")
			);
		});

		listview.page.add_menu_item(__("Fill Missing Attendance IDs"), () => {
			frappe.call({
				method: "hikvision_integration.api.enqueue_fill_missing_attendance_ids",
				callback: () => frappe.show_alert({ message: __("Job queued"), indicator: "green" }),
			});
		});
	},
};
