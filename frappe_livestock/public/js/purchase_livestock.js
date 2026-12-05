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

// Chick rows: the app creates and numbers the batch on submit, so don't open ERPNext's
// Add Batch Nos dialog (it is skipped for rows that use the plain batch fields).
frappe.ui.form.on("Purchase Receipt Item", {
	item_code(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!frm.doc.is_return && (frappe.boot.livestock_stocking_items || []).includes(row.item_code)) {
			row.use_serial_batch_fields = 1;
		}
	},
});
