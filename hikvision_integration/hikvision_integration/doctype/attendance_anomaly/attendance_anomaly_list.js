frappe.listview_settings["Attendance Anomaly"] = {
	add_fields: ["status"],
	get_indicator(doc) {
		const colours = { "Pending Appeal": "orange", "Under HR Review": "blue", Approved: "green", Rejected: "red", Dismissed: "gray" };
		return [__(doc.status), colours[doc.status] || "gray", "status,=," + doc.status];
	},
	onload(listview) {
		if (!["System Manager", "HR Manager", "HR User"].some((role) => frappe.user.has_role(role))) return;

		listview.page.add_inner_button(__("Review Page"), () => frappe.set_route("attendance-review"));

		const resolve = (action, question) => {
			const names = listview.get_checked_items(true);
			if (!names.length) {
				frappe.msgprint(__("Tick at least one exception first."));
				return;
			}
			frappe.confirm(question.replace("{0}", names.length), () =>
				frappe.call({
					method: "hikvision_integration.axon_engine.resolve_anomaly_batch",
					args: { anomaly_names: names, action },
					freeze: true,
					callback: (r) => {
						frappe.msgprint(r.message.message);
						listview.refresh();
					},
				})
			);
		};

		listview.page.add_actions_menu_item(__("Approve as Remote Duty (8h)"), () =>
			resolve("REMOTE_DUTY", __("Approve {0} exceptions as 8 hours of remote duty?"))
		);
		listview.page.add_actions_menu_item(__("Confirm as Unexcused Absence"), () =>
			resolve("UNEXCUSED_ABSENT", __("Mark {0} exceptions as unexcused absence?"))
		);
		listview.page.add_menu_item(__("Re-check Recent Attendance"), () =>
			frappe.call({
				method: "hikvision_integration.axon_engine.process_axon_attendance",
				freeze: true,
				freeze_message: __("Re-checking attendance..."),
				callback: (r) => {
					frappe.msgprint(r.message);
					listview.refresh();
				},
			})
		);
	},
};
