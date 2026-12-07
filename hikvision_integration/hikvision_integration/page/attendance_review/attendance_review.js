frappe.pages["attendance-review"].on_page_load = (wrapper) => {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Attendance Review"), single_column: true });
	wrapper.review = new AttendanceReview(page);
};

frappe.pages["attendance-review"].on_page_show = (wrapper) => wrapper.review && wrapper.review.reload();

class AttendanceReview {
	constructor(page) {
		this.page = page;
		this.cases = [];
		this.total = 0;
		this.department = page.add_field({
			fieldname: "department", label: __("Department"), fieldtype: "Select", options: [""],
			change: () => this.reload(),
		});
		this.date = page.add_field({
			fieldname: "date", label: __("Date"), fieldtype: "Date", change: () => this.reload(),
		});
		this.missing = page.add_field({
			fieldname: "missing", label: __("Type"), fieldtype: "Select",
			options: ["", { value: "out", label: __("No clock-out") }, { value: "in", label: __("No clock-in") }],
			change: () => this.reload(),
		});
		this.order = page.add_field({
			fieldname: "order", label: __("Order"), fieldtype: "Select", default: "Newest first",
			options: ["Newest first", "Oldest first"], change: () => this.reload(),
		});
		this.$body = $('<div class="attendance-review"></div>').appendTo(page.main);
		this.$body.append(`<style>
			.attendance-review { max-width: 760px; margin: 0 auto; padding: 12px 12px 32px; }
			.ar-count { color: var(--text-muted); margin-bottom: 10px; }
			.ar-case { border: 1px solid var(--border-color); border-radius: 10px; background: var(--card-bg); padding: 14px 16px; margin-bottom: 12px; }
			.ar-head { display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; }
			.ar-name { font-weight: 600; }
			.ar-meta { color: var(--text-muted); font-size: var(--text-sm); }
			.ar-head .indicator-pill { margin-left: auto; }
			.ar-story { margin: 8px 0; font-size: var(--text-base); }
			.ar-days { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-bottom: 10px; }
			.ar-day { border: 1px solid var(--border-color); border-radius: 8px; padding: 6px 10px; font-size: var(--text-sm); }
			.ar-day small { display: block; color: var(--text-muted); }
			.ar-day.flagged { border-color: var(--yellow-500); background: var(--control-bg); }
			.ar-warning { background: var(--control-bg); border-left: 3px solid var(--orange-500); padding: 6px 10px; margin-bottom: 10px; }
			.ar-actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
			.ar-actions input { width: 110px; }
			.ar-result { color: var(--text-muted); font-size: var(--text-sm); }
			.ar-links { margin-left: auto; display: flex; gap: 12px; font-size: var(--text-sm); }
			.ar-bulk { position: sticky; top: var(--page-head-height, 48px); z-index: 3; display: flex; gap: 8px; align-items: center;
				flex-wrap: wrap; background: var(--bg-color); padding: 8px 0; margin-bottom: 8px; }
			.ar-bulk label { margin: 0 8px 0 0; display: flex; gap: 6px; align-items: center; }
			.ar-bulk input, .ar-head input { margin: 0; }
			.ar-selected { color: var(--text-muted); margin-right: 4px; }
			.ar-case.selected { border-color: var(--primary); }
			.ar-foot { display: flex; gap: 8px; }
		</style>`);
		this.$count = $('<div class="ar-count"></div>').appendTo(this.$body);
		this.$bulk = $(`
			<div class="ar-bulk">
				<label><input type="checkbox" class="ar-all"> ${__("Select all shown")}</label>
				<span class="ar-selected"></span>
				<button class="btn btn-primary btn-sm" data-bulk="present">${__("Mark present")}</button>
				<button class="btn btn-default btn-sm" data-bulk="absent">${__("Mark absent")}</button>
				<button class="btn btn-default btn-sm" data-bulk="not_real">${__("Not a real absence")}</button>
			</div>`).appendTo(this.$body);
		this.$list = $("<div></div>").appendTo(this.$body);
		this.$foot = $('<div class="ar-foot"></div>').appendTo(this.$body);
		this.$more = $(`<button class="btn btn-default btn-sm">${__("Show more")}</button>`)
			.appendTo(this.$foot)
			.on("click", () => this.load());
		this.$show_all = $('<button class="btn btn-default btn-sm"></button>')
			.appendTo(this.$foot)
			.on("click", () => this.load(500));
		this.bind();
	}

	reload() {
		this.cases = [];
		this.$list.empty();
		this.load();
	}

	load(page_length) {
		const request = (this.request = (this.request || 0) + 1);
		frappe.call({
			method: "hikvision_integration.review_queue.get_queue",
			args: {
				department: this.department.get_value(),
				date: this.date.get_value(),
				order: this.order.get_value() === "Oldest first" ? "asc" : "desc",
				missing: this.missing.get_value(),
				start: this.cases.length,
				page_length,
			},
			callback: ({ message }) => {
				if (request !== this.request) return;
				this.total = message.total;
				this.set_departments(message.departments);
				message.cases.forEach((item) => {
					this.cases.push(item);
					this.$list.append(this.card(item));
				});
				this.update_count();
			},
		});
	}

	set_departments(departments) {
		const current = this.department.get_value();
		this.department.df.options = ["", ...departments];
		this.department.refresh();
		this.department.$input.val(current);
	}

	update_count() {
		this.$count.text(this.total ? __("{0} to decide", [this.total]) : __("Nothing to decide."));
		this.$foot.toggle(this.cases.length < this.total);
		this.$show_all.text(__("Show all {0}", [this.total]));
		this.update_selection();
	}

	selected() {
		return this.$list.find(".ar-select:checked").closest(".ar-case").toArray().map((element) => {
			const $card = $(element);
			const item = this.cases.find((c) => c.name === $card.attr("data-name"));
			return { $card, item, time: $card.find(".ar-time").val() };
		});
	}

	update_selection() {
		const count = this.selected().length;
		this.$list.find(".ar-case").each((_, element) => {
			$(element).toggleClass("selected", $(element).find(".ar-select").prop("checked"));
		});
		this.$bulk.toggle(this.cases.length > 0);
		this.$bulk.find(".ar-selected").text(count ? __("{0} selected", [count]) : "");
		this.$bulk.find("[data-bulk]").prop("disabled", !count);
		if (!count) this.$bulk.find(".ar-all").prop("checked", false);
	}

	select_all(checked) {
		let skipped = 0;
		this.$list.find(".ar-case").each((_, element) => {
			const warned = $(element).find(".ar-warning").length > 0;
			if (checked && warned) skipped += 1;
			$(element).find(".ar-select").prop("checked", checked && !warned);
		});
		this.update_selection();
		if (skipped) {
			frappe.show_alert({
				message: __("{0} with a warning left unticked. Check them one by one.", [skipped]),
				indicator: "orange",
			}, 7);
		}
	}

	bulk(action) {
		const chosen = this.selected();
		if (!chosen.length) return;
		const count = chosen.length;
		const send = (note, time) =>
			this.decide_many(action, chosen.map((c) => ({ name: c.item.name, time: time || c.time })), note);

		if (action === "absent") {
			frappe.confirm(__("Mark {0} cases absent?", [count]), () => send());
		} else if (action === "not_real") {
			frappe.prompt(
				{ fieldname: "note", fieldtype: "Small Text", label: __("Why are these not real absences?"), reqd: 1 },
				({ note }) => send(note),
				__("Remove {0} absences", [count]),
				__("Remove")
			);
		} else {
			const guesses = __("Each person is recorded with the time shown on their card. Those times are suggestions.");
			const same_type = chosen.every((c) => c.item.missing === chosen[0].item.missing);
			const fields = [{ fieldname: "help", fieldtype: "HTML", options: `<p>${guesses}</p>` }];
			if (same_type) {
				fields.push({
					fieldname: "time", fieldtype: "Data",
					label: chosen[0].item.missing === "in"
						? __("Or use one arrival time for all (for example 08:00)")
						: __("Or use one leaving time for all (for example 17:00)"),
				});
			}
			const dialog = new frappe.ui.Dialog({
				title: __("Mark {0} cases present", [count]),
				fields,
				primary_action_label: __("Mark present"),
				primary_action: (values) => {
					const time = (values.time || "").trim();
					if (time && !/^([01]?\d|2[0-3]):[0-5]\d$/.test(time)) {
						frappe.msgprint(__("Write the time as 24-hour HH:MM, for example 17:00."));
						return;
					}
					dialog.hide();
					send(null, time);
				},
			});
			dialog.show();
		}
	}

	decide_many(action, cases, note) {
		frappe.call({
			method: "hikvision_integration.review_queue.decide_many",
			type: "POST",
			args: { action, cases, note },
			freeze: true,
			freeze_message: __("Saving..."),
			callback: ({ message }) => {
				if (message.done.length) {
					frappe.show_alert({ message: __("{0} cases saved", [message.done.length]), indicator: "green" });
				}
				if (message.failed.length) {
					const esc = frappe.utils.escape_html;
					const rows = message.failed.map((f) => {
						const item = this.cases.find((c) => c.name === f.name);
						return `<li>${esc((item && item.employee_name) || f.name)}: ${esc(f.reason)}</li>`;
					});
					frappe.msgprint({ title: __("Not saved"), message: `<ul>${rows.join("")}</ul>`, indicator: "orange" });
				}
				this.reload();
			},
		});
	}

	card(item) {
		const esc = frappe.utils.escape_html;
		const missing_in = item.missing === "in";
		const date = (value) => moment(value).format("ddd D MMM");
		const clock = item.punch.substr(11, 5);
		const story = missing_in
			? __("Clocked out at {0}, but never clocked in.", [clock])
			: __("Clocked in at {0}, but never clocked out.", [clock]);
		const days = item.days
			.map((day) => {
				const text = day.empty ? __("No punches") : __("{0} to {1}", [day.from || "?", day.to || "?"]);
				return `<div class="ar-day ${day.flagged ? "flagged" : ""}"><small>${date(day.date)}</small>${text}</div>`;
			})
			.join("");
		const note = item.explanation ? `<div class="ar-meta">${__("Explanation")}: ${esc(item.explanation)}</div>` : "";
		const warning = item.warning ? `<div class="ar-warning">${esc(item.warning)}</div>` : "";
		const $card = $(`
			<div class="ar-case" data-name="${esc(item.name)}">
				<div class="ar-head">
					<input type="checkbox" class="ar-select" aria-label="${__("Select")}">
					<span class="ar-name">${esc(item.employee_name || item.employee)}</span>
					<span class="ar-meta">${esc(item.department || "")} · ${date(item.date)} · ${esc(item.shift || "")}</span>
					<span class="indicator-pill orange">${missing_in ? __("No clock-in") : __("No clock-out")}</span>
				</div>
				<div class="ar-story">${story}</div>
				${warning}${note}
				<div class="ar-days">${days}</div>
				<div class="ar-actions">
					<label class="mb-0">${missing_in ? __("Arrived at") : __("Left at")}</label>
					<input type="time" class="form-control input-sm ar-time" value="${esc(item.suggestion)}"
						title="${__("Suggested from {0}", [__(item.suggestion_source)])}">
					<button class="btn btn-primary btn-sm" data-action="present">${__("Mark present")}</button>
					<button class="btn btn-default btn-sm" data-action="absent">${__("Mark absent")}</button>
					<span class="ar-result"></span>
					<span class="ar-links">
						<a href="#" data-action="not_real">${__("Not a real absence")}</a>
						<a href="/desk/attendance-anomaly/${encodeURIComponent(item.name)}">${__("Open record")}</a>
					</span>
				</div>
			</div>`);
		this.show_result($card, item);
		return $card;
	}

	show_result($card, item) {
		const value = $card.find(".ar-time").val();
		const $result = $card.find(".ar-result");
		if (!value) return $result.text("");
		const minutes = (text) => Number(text.substr(0, 2)) * 60 + Number(text.substr(3, 2));
		const punch = minutes(item.punch.substr(11, 5));
		const [from, to] = item.missing === "in" ? [minutes(value), punch] : [punch, minutes(value)];
		const worked = (to - from + 1440) % 1440 || 1440;
		const length = __("{0} h {1} min", [Math.floor(worked / 60), worked % 60]);
		if (worked > 16 * 60) return $result.text(__("{0} is too long. Check the time.", [length]));
		$result.text(
			worked < 240 ? __("Records a half day, {0}", [length]) : __("Records {0}", [length])
		);
	}

	bind() {
		const find = (element) => {
			const $card = $(element).closest(".ar-case");
			return [$card, this.cases.find((c) => c.name === $card.attr("data-name"))];
		};
		this.$list.on("change", ".ar-select", () => this.update_selection());
		this.$bulk.on("change", ".ar-all", (event) => this.select_all(event.target.checked));
		this.$bulk.on("click", "[data-bulk]", (event) => this.bulk($(event.currentTarget).attr("data-bulk")));
		this.$list.on("input change", ".ar-time", (event) => this.show_result(...find(event.target)));
		this.$list.on("click", "[data-action]", (event) => {
			event.preventDefault();
			const [$card, item] = find(event.target);
			const action = $(event.target).attr("data-action");
			const who = frappe.utils.escape_html(item.employee_name || item.employee);
			if (action === "present") {
				this.decide($card, item, { action, time: $card.find(".ar-time").val() });
			} else if (action === "absent") {
				frappe.confirm(__("Mark {0} absent for this day?", [who]), () => this.decide($card, item, { action }));
			} else {
				frappe.prompt(
					{ fieldname: "note", fieldtype: "Small Text", label: __("Why is this not a real absence?"), reqd: 1 },
					({ note }) => this.decide($card, item, { action, note }),
					__("Remove the absence for {0}", [who]),
					__("Remove")
				);
			}
		});
	}

	decide($card, item, args) {
		const $controls = $card.find("button, input").prop("disabled", true);
		frappe.call({
			method: "hikvision_integration.review_queue.decide",
			type: "POST",
			args: { name: item.name, ...args },
			callback: ({ message }) => {
				const who = frappe.utils.escape_html(item.employee_name || item.employee);
				frappe.show_alert({ message: `${who}: ${message.attendance}`, indicator: "green" });
				this.cases = this.cases.filter((c) => c.name !== item.name);
				this.total -= 1;
				$card.slideUp(150, () => {
					$card.remove();
					this.update_selection();
				});
				this.update_count();
				if (!this.cases.length && this.total) this.load();
			},
			error: () => $controls.prop("disabled", false),
		});
	}
}
