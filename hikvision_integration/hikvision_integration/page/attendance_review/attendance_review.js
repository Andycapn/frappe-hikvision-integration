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
		</style>`);
		this.$count = $('<div class="ar-count"></div>').appendTo(this.$body);
		this.$list = $("<div></div>").appendTo(this.$body);
		this.$more = $(`<button class="btn btn-default btn-sm">${__("Show more")}</button>`)
			.appendTo(this.$body)
			.on("click", () => this.load());
		this.bind();
	}

	reload() {
		this.cases = [];
		this.$list.empty();
		this.load();
	}

	load() {
		const request = (this.request = (this.request || 0) + 1);
		frappe.call({
			method: "hikvision_integration.review_queue.get_queue",
			args: {
				department: this.department.get_value(),
				date: this.date.get_value(),
				order: this.order.get_value() === "Oldest first" ? "asc" : "desc",
				start: this.cases.length,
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
		this.$more.toggle(this.cases.length < this.total);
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
				$card.slideUp(150, () => $card.remove());
				this.update_count();
				if (!this.cases.length && this.total) this.load();
			},
			error: () => $controls.prop("disabled", false),
		});
	}
}
