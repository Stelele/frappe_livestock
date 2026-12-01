import frappe
from frappe import _
from frappe.utils import getdate


def batch_code(prefix: str, placement_date: str) -> str:
	"""`{prefix}-{YYYY-MM-DD}`, suffixed -2, -3… while a Project with that name exists."""
	base = f"{prefix}-{getdate(placement_date).isoformat()}"
	code, n = base, 1
	while frappe.db.exists("Project", code):
		n += 1
		code = f"{base}-{n}"
	return code


def stage_batch_id(code: str, item_code: str, template: str) -> str:
	doc = frappe.get_cached_doc("Livestock Template", template)
	if item_code == doc.stocking_item:
		return f"{code}-DOC"
	for idx, stage in enumerate(doc.stages):
		if stage.stage_item == item_code:
			return f"{code}-S{idx + 1}"
	frappe.throw(_("Item {0} is not part of template {1}").format(item_code, template))


def ensure_batch(batch_id: str, item_code: str, project: str) -> str:
	if not frappe.db.exists("Batch", batch_id):
		frappe.get_doc(
			{"doctype": "Batch", "batch_id": batch_id, "item": item_code, "livestock_project": project}
		).insert(ignore_permissions=True)
	return batch_id
