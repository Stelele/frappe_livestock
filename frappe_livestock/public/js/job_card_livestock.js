// A livestock week card is a checklist plus a death log: no timers, no manual time logs (the app
// writes one log spanning the week when it closes the card). Attachments stay standard.
frappe.ui.form.on("Job Card", {
	refresh(frm) {
		const livestock = !!frm.doc.livestock_week;
		frm.toggle_display(["job_card_dashboard", "time_logs"], !livestock);
		// tabs are not in fields_dict, so the Time logs tab is hidden through its layout object
		const time_tab = frm.layout.tabs.find((tab) => tab.df.fieldname === "scheduled_time_tab");
		if (time_tab) {
			time_tab.df.hidden = livestock ? 1 : 0;
			time_tab.refresh();
		}
		if (!livestock) return;

		// the timer and its Start/Pause buttons live in the job_card_dashboard field hidden above
		frm.events.hide_timer?.(frm);
		frm.set_intro(
			frm.doc.docstatus === 0
				? __(
						"Week {0}: tick the tasks and log any deaths. The card closes itself when the week ends.",
						[frm.doc.livestock_week]
				  )
				: __("Week {0} is closed.", [frm.doc.livestock_week]),
			frm.doc.docstatus === 0 ? "blue" : "green"
		);
	},
});
