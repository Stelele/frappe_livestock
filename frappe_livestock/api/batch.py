import erpnext
import frappe
from frappe import _

from frappe_livestock.livestock import purchases, stage_change

ROLES = {"Purchase User", "Purchase Manager", "Stock User", "Manufacturing User", "System Manager"}
STAGE_CHANGE_ROLES = {"Manufacturing User", "Stock Manager", "System Manager"}


@frappe.whitelist()
def active_batches() -> list[dict]:
	if not ROLES.intersection(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	company = frappe.db.get_single_value("Livestock Settings", "company") or erpnext.get_default_company()
	return purchases.active_batches(company)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def project_query(doctype, txt, searchfield, start, page_len, filters):
	"""Link query for a purchase row's project: batches (with label) for input items, else ordinary projects."""
	if not frappe.has_permission("Project", "read"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	filters = frappe.parse_json(filters) if isinstance(filters, str) else (filters or {})
	if purchases.is_input_item_any(filters.get("item_code")):
		company = frappe.db.get_single_value("Livestock Settings", "company") or erpnext.get_default_company()
		needle = (txt or "").lower()
		rows = [
			(b["project"], b["label"])
			for b in purchases.active_batches(company)
			if needle in b["label"].lower()
		]
		return rows[int(start) : int(start) + int(page_len)]
	like = f"%{txt}%"
	return frappe.get_all(
		"Project",
		filters={"status": ["!=", "Cancelled"]},
		or_filters={"name": ["like", like], "project_name": ["like", like]},
		fields=["name", "project_name"],
		order_by="name",
		start=int(start),
		page_length=int(page_len),
		as_list=True,
	)


@frappe.whitelist(methods=["POST"])
def confirm_stage_change(project: str, posting_date: str, slot: str | None = None) -> str:
	"""The owner's one-tap confirm of a batch's physical move to its next stage."""
	if not STAGE_CHANGE_ROLES.intersection(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return stage_change.confirm(project, posting_date, slot or None)
