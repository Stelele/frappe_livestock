// Limit the item rows' project picker to active livestock batches.
// Simplest correct choice: restrict for all rows (a feed purchase for a non-batch project is not a
// supported case); the query is a plain filter on livestock_status, so no server call is needed.
const livestock_batch_query = (frm) => {
	frm.set_query("project", "items", () => ({
		filters: { livestock_status: ["in", ["Growing", "Selling"]] },
	}));
};

["Purchase Order", "Purchase Receipt", "Purchase Invoice"].forEach((doctype) => {
	frappe.ui.form.on(doctype, { setup: livestock_batch_query });
});
