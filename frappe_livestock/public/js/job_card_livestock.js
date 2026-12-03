// A livestock week card is a checklist plus a death log: no timers, no manual time logs (the app
// writes one log spanning the week when it closes the card). Attachments stay standard.
// The checklist is rendered server-side from templates/livestock/week_tasks.html (week_checklist).
const LV_CARD_API = "frappe_livestock.api.batch";

frappe.ui.form.on("Job Card", {
	refresh(frm) {
		const livestock = !!frm.doc.livestock_week && !frm.is_new();
		frm.toggle_display(["job_card_dashboard", "time_logs"], !livestock);
		// tabs are not in fields_dict, so the Time logs tab is hidden through its layout object
		const time_tab = frm.layout.tabs.find((tab) => tab.df.fieldname === "scheduled_time_tab");
		if (time_tab) {
			time_tab.df.hidden = livestock ? 1 : 0;
			time_tab.refresh();
		}
		// the checklist replaces the task grid, whose row editor is no tap target on a phone
		frm.toggle_display("livestock_week_tasks", !livestock);
		frm.layout.wrapper.find(".lv-checklist-host").remove();
		if (!livestock) return;

		// the timer and its Start/Pause buttons live in the job_card_dashboard field hidden above
		frm.events.hide_timer?.(frm);
		// not relied on alone: hide the timer wrapper and the job buttons ourselves
		frm.fields_dict.job_card_dashboard?.$wrapper?.hide();
		frm.layout.wrapper
			.find(
				".jcd-btn-start, .jcd-btn-pause, .jcd-btn-resume, .jcd-btn-complete, .jcd-btn-move"
			)
			.hide();
		["Start Job", "Pause Job", "Resume Job", "Complete Job"].forEach((label) =>
			frm.remove_custom_button(__(label))
		);
		frm.set_intro(
			frm.doc.docstatus === 0
				? __(
						"Week {0}: tick the tasks and log any deaths. The card closes itself when the week ends.",
						[frm.doc.livestock_week]
				  )
				: __("Week {0} is closed.", [frm.doc.livestock_week]),
			frm.doc.docstatus === 0 ? "blue" : "green"
		);
		livestock_render_checklist(frm);
	},
});

let livestock_checklist_token = 0;

async function livestock_render_checklist(frm) {
	const token = ++livestock_checklist_token;
	const card = frm.doc.name;
	let html;
	try {
		({ html } = await frappe.xcall(`${LV_CARD_API}.week_checklist`, { card }));
	} catch (error) {
		frappe.show_alert({ message: __("Could not load the week's tasks."), indicator: "red" });
		return;
	}
	// a newer refresh or another card was opened while this one loaded
	if (token !== livestock_checklist_token || frm.doc.name !== card) return;
	frm.layout.wrapper.find(".lv-checklist-host").remove();
	const title = $(document.createElement("div"))
		.addClass("lv-checklist-title")
		.text(__("Week {0} tasks", [frm.doc.livestock_week]));
	const host = $(document.createElement("div"))
		.addClass("lv-checklist-host")
		.append(title)
		.append(html);
	const tasks_field = frm.fields_dict.livestock_week_tasks;
	if (tasks_field) host.insertBefore(tasks_field.$wrapper);
	else frm.layout.wrapper.find(".form-page").first().prepend(host);

	host.on("change", ".lv-task-check", async (event) => {
		const input = event.currentTarget;
		const row = input.dataset.lvTask;
		input.disabled = true;
		try {
			const done = await frappe.xcall(`${LV_CARD_API}.set_week_task`, {
				card,
				row,
				done: input.checked ? 1 : 0,
			});
			// keep the loaded doc in step without marking the form dirty (if it is still this card)
			const local =
				frm.doc.name === card &&
				(frm.doc.livestock_week_tasks || []).find((task) => task.name === row);
			if (local) local.done = done;
			$(input).closest(".lv-task").toggleClass("lv-task-done", !!done);
		} catch (error) {
			input.checked = !input.checked;
			$(input).closest(".lv-task").toggleClass("lv-task-done", input.checked);
			frappe.show_alert({
				message: error?.message || __("Could not save the task."),
				indicator: "red",
			});
		} finally {
			// only this card's state decides: the form may have moved to another card meanwhile
			input.disabled = frm.doc.name !== card || frm.doc.docstatus !== 0;
		}
	});
}
