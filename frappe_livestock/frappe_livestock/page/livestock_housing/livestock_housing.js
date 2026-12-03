// Housing: every house with its slots (who is in each, or how long it has rested).
// The grid is rendered server-side from templates/livestock/housing_overview.html.
frappe.pages["livestock-housing"].on_page_load = (wrapper) => {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Housing"),
		single_column: true,
	});
	const body = $(document.createElement("div")).addClass("lv-housing-page").appendTo(page.main);
	const load = async () => {
		try {
			const overview = await frappe.xcall("frappe_livestock.api.batch.housing_overview");
			body.html(overview.html);
		} catch (error) {
			console.error(error);
			body.empty();
			frappe.show_alert({ message: __("Could not load housing."), indicator: "red" });
		}
	};
	page.set_secondary_action(__("Refresh"), load, "refresh");
	wrapper.livestock_load = load;
};

frappe.pages["livestock-housing"].on_page_show = (wrapper) => wrapper.livestock_load?.();
