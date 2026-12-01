import erpnext
import frappe
from frappe import _

from frappe_livestock.livestock import purchases

ROLES = {"Purchase User", "Purchase Manager", "Stock User", "Manufacturing User", "System Manager"}


@frappe.whitelist()
def active_batches() -> list[dict]:
	if not ROLES.intersection(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	company = frappe.db.get_single_value("Livestock Settings", "company") or erpnext.get_default_company()
	return purchases.active_batches(company)
