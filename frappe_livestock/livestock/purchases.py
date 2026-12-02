"""Feed and medicine purchases land on the chosen batch (spec §7.2).

A batch is a Project. An input item (feed, medicine) bought against a batch is received into the
batch's current location, so ERPNext's own Stock Ledger carries the cost to the project.
"""

import frappe
from frappe.utils import cint, date_diff, getdate, today

ACTIVE = ("Growing", "Selling")


def current_location(project: str) -> str:
	"""The slot while Growing, the template's selling warehouse while Selling."""
	status, slot, template = frappe.db.get_value(
		"Project", project, ["livestock_status", "livestock_slot", "livestock_template"]
	)
	if status == "Selling":
		return frappe.db.get_value("Livestock Template", template, "selling_warehouse")
	return slot


def active_batches(company: str) -> list[dict]:
	rows = frappe.get_all(
		"Project",
		filters={"company": company, "livestock_status": ["in", ACTIVE]},
		fields=["name", "livestock_placement_date"],
		order_by="livestock_placement_date, name",
	)
	batches = []
	for row in rows:
		week = date_diff(today(), getdate(row.livestock_placement_date)) // 7 + 1
		location = current_location(row.name)
		batches.append({"project": row.name, "label": f"{row.name} · wk{week} · {location}"})
	return batches


def is_input_item(item_code: str, template: str) -> bool:
	item_group = frappe.db.get_value("Item", item_code, "item_group")
	return bool(
		item_group
		and frappe.db.exists(
			"Livestock Input Group",
			{"parent": template, "parenttype": "Livestock Template", "item_group": item_group},
		)
	)


def _stocks(doc) -> bool:
	return doc.doctype != "Purchase Invoice" or cint(doc.get("update_stock"))


def is_livestock_location(warehouse: str | None) -> bool:
	"""A house slot (child of a house-role group) or some template's selling warehouse."""
	if not warehouse:
		return False
	if frappe.db.exists("Livestock Template", {"selling_warehouse": warehouse}):
		return True
	parent = frappe.db.get_value("Warehouse", warehouse, "parent_warehouse")
	return bool(parent and frappe.db.get_value("Warehouse", parent, "livestock_house_role"))


def route_input_rows(doc, method=None):
	"""before_validate on Purchase Order / Receipt / Invoice: send input-item rows to their batch's location.

	A row with a batch chosen always goes to that batch. A row without one is given the only active
	batch, unless the user sent it to an ordinary (non-livestock) warehouse, e.g. a feed store.
	"""
	if not doc.get("company"):
		return
	active = None
	for row in doc.get("items") or []:
		if row.project:
			status, template = frappe.db.get_value(
				"Project", row.project, ["livestock_status", "livestock_template"]
			) or (None, None)
			if status not in ACTIVE:
				continue
		else:
			if _stocks(doc) and row.warehouse and not is_livestock_location(row.warehouse):
				continue
			if active is None:
				active = frappe.get_all(
					"Project",
					filters={"company": doc.company, "livestock_status": ["in", ACTIVE]},
					fields=["name", "livestock_template"],
					limit=2,
				)
			if len(active) != 1:
				continue
			template = active[0].livestock_template
		if not (row.item_code and template and is_input_item(row.item_code, template)):
			continue
		if not row.project:
			row.project = active[0].name
		if _stocks(doc):
			row.warehouse = current_location(row.project)


def is_input_item_any(item_code: str | None) -> bool:
	item_group = item_code and frappe.db.get_value("Item", item_code, "item_group")
	return bool(
		item_group
		and frappe.db.exists(
			"Livestock Input Group", {"parenttype": "Livestock Template", "item_group": item_group}
		)
	)
