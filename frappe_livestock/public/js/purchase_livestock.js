// Input items (feed, medicine) pick from active livestock batches; other items pick ordinary projects.
const livestock_project_query = (frm) => {
	frm.set_query("project", "items", (doc, cdt, cdn) => ({
		query: "frappe_livestock.api.batch.project_query",
		filters: { item_code: locals[cdt][cdn].item_code },
	}));
};

// On refresh, not setup: ERPNext's buying controller sets its own row project query in onload,
// which runs after setup and would replace this one.
["Purchase Order", "Purchase Receipt", "Purchase Invoice"].forEach((doctype) => {
	frappe.ui.form.on(doctype, { refresh: livestock_project_query });
});
