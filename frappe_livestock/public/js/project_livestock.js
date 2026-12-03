// Livestock batch overview on the Project form: header, stats, week timeline and the two capture
// actions, shown on the Overview tab. The HTML is rendered server-side from
// templates/livestock/*.html (batch_overview API); nothing is built from strings here.
const LV_API = "frappe_livestock.api.batch";
// only the latest refresh may render: an older response arriving last would paint stale state
let livestock_overview_token = 0;

frappe.ui.form.on("Project", {
	refresh(frm) {
		// Frappe reuses the form: a batch's view must not linger on the next Project opened
		frm.layout.wrapper.find(".lv-batch-host").remove();
		frm.fields_dict.overview_dashboard?.$wrapper.show();
		if (frm.is_new() || !frm.doc.livestock_template) return;
		// a user without the livestock roles sees the plain Project form, not a permission popup
		if (!frappe.boot.livestock_ui) return;
		frm.events.livestock_overview(frm);
	},

	async livestock_overview(frm) {
		const token = ++livestock_overview_token;
		let overview;
		try {
			overview = await frappe.xcall(`${LV_API}.batch_overview`, { project: frm.doc.name });
		} catch (error) {
			frappe.show_alert({ message: __("Could not load the batch view."), indicator: "red" });
			return;
		}
		if (token !== livestock_overview_token) return;
		if (!overview || frm.doc.name !== overview.code) return;

		// the batch view takes the Overview tab's place: a batch has no Tasks for ERPNext's overview
		const overview_field = frm.fields_dict.overview_dashboard;
		overview_field?.$wrapper.hide();
		frm.layout.wrapper.find(".lv-batch-host").remove();
		const host = $(document.createElement("div"))
			.addClass("lv-batch-host")
			.html(overview.html);
		if (overview_field) host.insertBefore(overview_field.$wrapper);
		else frm.layout.wrapper.find(".form-page").first().prepend(host);
		// on a phone the form's own buttons fold into a menu, so the view carries them too
		host.off("click.lv").on("click.lv", "[data-lv-action]", (event) => {
			const action = event.currentTarget.dataset.lvAction;
			if (action === "log-mortality") livestock_log_mortality(frm);
			if (action === "move") livestock_confirm_move(frm);
		});

		if (overview.active) {
			frm.add_custom_button(__("Log mortality"), () =>
				livestock_log_mortality(frm)
			).addClass("btn-primary");
		}
		if (overview.move && overview.can_move) {
			const label = overview.move.next_role
				? __("Move to {0}", [overview.move.next_role])
				: __("Move to selling");
			frm.add_custom_button(label, () => livestock_confirm_move(frm));
		}
	},
});

function livestock_log_mortality(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Log mortality"),
		fields: [
			{
				fieldname: "qty",
				fieldtype: "Int",
				label: __("Birds died"),
				reqd: 1,
				non_negative: 1,
			},
			{
				fieldname: "posting_date",
				fieldtype: "Date",
				label: __("Date"),
				reqd: 1,
				default: frappe.datetime.get_today(),
				max_date: frappe.datetime.str_to_obj(frappe.datetime.get_today()),
			},
			{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason") },
		],
		primary_action_label: __("Log"),
		async primary_action(values) {
			dialog.disable_primary_action();
			try {
				const metrics = await frappe.xcall(`${LV_API}.log_mortality`, {
					project: frm.doc.name,
					qty: values.qty,
					reason: values.reason,
					posting_date: values.posting_date,
				});
				dialog.hide();
				frappe.show_alert({
					message: __("Logged. {0} birds alive.", [metrics.alive]),
					indicator: "green",
				});
				frm.reload_doc();
			} catch (error) {
				frappe.show_alert({
					message: error?.message || __("Could not log the deaths."),
					indicator: "red",
				});
			} finally {
				dialog.enable_primary_action();
			}
		},
	});
	const qty = dialog.fields_dict.qty;
	qty.$wrapper.addClass("lv-big-input");
	qty.$input.attr({ inputmode: "numeric", pattern: "[0-9]*" });
	dialog.show();
	dialog.$wrapper.one("shown.bs.modal", () => qty.$input.trigger("focus"));
}

async function livestock_confirm_move(frm) {
	const project = frm.doc.name;
	// the batch view may be minutes old: the dialog confirms what is due now
	let overview;
	try {
		overview = await frappe.xcall(`${LV_API}.batch_overview`, { project });
	} catch (error) {
		frappe.show_alert({ message: __("Could not load the move."), indicator: "red" });
		return;
	}
	if (!overview || overview.code !== frm.doc.name) return;
	const move = overview.move;
	if (!move) {
		frappe.show_alert({ message: __("No move is due for this batch."), indicator: "orange" });
		frm.reload_doc();
		return;
	}
	const fields = [
		{ fieldname: "summary", fieldtype: "HTML", options: overview.move_html },
		{
			fieldname: "posting_date",
			fieldtype: "Date",
			label: __("Moved on"),
			reqd: 1,
			default: frappe.datetime.get_today(),
			max_date: frappe.datetime.str_to_obj(frappe.datetime.get_today()),
		},
	];
	if (move.next_role) {
		fields.push({
			fieldname: "slot",
			fieldtype: "Select",
			label: __("Into {0} slot", [move.next_role]),
			reqd: 1,
			options: move.free_slots,
			default: move.suggested_slot,
			description: move.free_slots.length ? "" : __("No free slot: empty one first."),
		});
	}
	const dialog = new frappe.ui.Dialog({
		title: __("Confirm move"),
		fields,
		primary_action_label: __("Confirm move"),
		async primary_action(values) {
			if (values.posting_date > frappe.datetime.get_today()) {
				frappe.show_alert({
					message: __("A stage move cannot be booked for a future date"),
					indicator: "red",
				});
				return;
			}
			dialog.disable_primary_action();
			try {
				await frappe.xcall(`${LV_API}.confirm_stage_change`, {
					project,
					posting_date: values.posting_date,
					slot: values.slot || null,
				});
				dialog.hide();
				frappe.show_alert({ message: __("Batch moved"), indicator: "green" });
				frm.reload_doc();
			} catch (error) {
				frappe.show_alert({
					message: error?.message || __("Could not move the batch."),
					indicator: "red",
				});
			} finally {
				dialog.enable_primary_action();
			}
		},
	});
	// nowhere to move the birds: the confirm stays off until a slot is emptied
	if (move.next_role && !move.free_slots.length) dialog.disable_primary_action();
	dialog.show();
}
