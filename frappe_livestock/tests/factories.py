import erpnext
import frappe
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.livestock import stage_change

PREFIX = "T-"


def _company():
	company = erpnext.get_default_company() or frappe.defaults.get_global_default("company")
	if company:
		return company
	# the test bootstrap sets no default company, so fall back to its standard one
	if frappe.db.exists("Company", "_Test Company"):
		return "_Test Company"
	return frappe.db.get_value("Company", {}, "name")


def _ensure(doctype, name, **values):
	if frappe.db.exists(doctype, name):
		return name
	doc = frappe.get_doc({"doctype": doctype, **values})
	doc.insert(ignore_permissions=True)
	return doc.name


def _item_group(name):
	return _ensure("Item Group", name, item_group_name=name, parent_item_group="All Item Groups")


def _item(name, item_group="All Item Groups", has_batch_no=0):
	return _ensure(
		"Item",
		name,
		item_code=name,
		item_name=name,
		item_group=item_group,
		stock_uom="Nos",
		is_stock_item=1,
		has_batch_no=has_batch_no,
		create_new_batch=1 if has_batch_no else 0,
	)


def _warehouse(name, company, parent=None, is_group=0):
	existing = frappe.db.get_value("Warehouse", {"warehouse_name": name, "company": company})
	if existing:
		return existing
	doc = frappe.get_doc(
		{
			"doctype": "Warehouse",
			"warehouse_name": name,
			"company": company,
			"parent_warehouse": parent,
			"is_group": is_group,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def make_broiler_setup() -> dict:
	"""Idempotently build a broiler template with its items, house roles, warehouses and supplier."""
	company = _company()

	feed_group = _item_group("T-Feed Group")
	medicine_group = _item_group("T-Medicine Group")
	for name in ("T-Day-Old Chick", "T-Broiler Grower", "T-Broiler"):
		_item(name, has_batch_no=1)
	feed_item = _item("T-Feed", feed_group)
	medicine_item = _item("T-Medicine", medicine_group)

	supplier_group = _ensure(
		"Supplier Group",
		"T-Supplier Group",
		supplier_group_name="T-Supplier Group",
		parent_supplier_group="All Supplier Groups",
	)
	supplier = _ensure("Supplier", "T-Supplier", supplier_name="T-Supplier", supplier_group=supplier_group)

	for role in ("T-Brooder", "T-Grow House"):
		_ensure("Livestock House Role", role, role_name=role)

	brooder_group = _warehouse("T-Brooder House", company, is_group=1)
	grow_group = _warehouse("T-Grow House", company, is_group=1)
	for group, role in ((brooder_group, "T-Brooder"), (grow_group, "T-Grow House")):
		frappe.db.set_value("Warehouse", group, "livestock_house_role", role)
	brooder_slots = [_warehouse(s, company, brooder_group) for s in ("T-Brooder Side A", "T-Brooder Side B")]
	grow_slots = [_warehouse(s, company, grow_group) for s in ("T-Grow Side A", "T-Grow Side B")]

	selling_warehouse = _warehouse("T-Shop", company)

	template = "T-Broiler"
	if not frappe.db.exists("Livestock Template", template):
		frappe.get_doc(
			{
				"doctype": "Livestock Template",
				"template_name": template,
				"batch_prefix": "T-BRL",
				"stocking_item": "T-Day-Old Chick",
				"selling_warehouse": selling_warehouse,
				"input_item_groups": [{"item_group": feed_group}, {"item_group": medicine_group}],
				"stages": [
					{
						"stage_item": "T-Broiler Grower",
						"from_item": "T-Day-Old Chick",
						"start_week": 1,
						"end_week": 4,
						"house_role": "T-Brooder",
					},
					{
						"stage_item": "T-Broiler",
						"from_item": "T-Broiler Grower",
						"start_week": 5,
						"end_week": 7,
						"house_role": "T-Grow House",
					},
				],
				"week_tasks": [
					{"week": 2, "task": "Vaccinate Gumboro"},
					{"week": 1, "task": "Check brooder temp"},
				],
			}
		).insert(ignore_permissions=True)

	return {
		"template": template,
		"company": company,
		"supplier": supplier,
		"brooder_slots": brooder_slots,
		"grow_slots": grow_slots,
		"selling_warehouse": selling_warehouse,
		"feed_item": feed_item,
		"medicine_item": medicine_item,
	}


def receive_chicks(qty: int, posting_date: str, rate: float = 1.0) -> str:
	"""Submit a Purchase Receipt of the broiler template's stocking item; returns its name."""
	setup = make_broiler_setup()
	doc = frappe.get_doc(
		{
			"doctype": "Purchase Receipt",
			"company": setup["company"],
			"supplier": setup["supplier"],
			"posting_date": posting_date,
			"set_posting_time": 1,
			"items": [{"item_code": "T-Day-Old Chick", "qty": qty, "rate": rate}],
		}
	)
	doc.insert(ignore_permissions=True)
	doc.submit()
	return doc.name


def run_to_selling(qty: int, placement_date: str, grow_on: str, sell_on: str) -> str:
	"""Receive `qty` chicks and confirm both stage moves, so the batch is Selling; returns its code.

	The confirms run with time frozen at their dates (ERPNext rejects future posting dates).
	"""
	template = make_broiler_setup()["template"]
	receive_chicks(qty, placement_date)
	code = frappe.db.get_value(
		"Project",
		{"livestock_template": template, "livestock_placement_date": placement_date},
		"name",
		order_by="creation desc",
	)
	for on in (grow_on, sell_on):
		with freeze_time(f"{on} 12:00:00"):
			stage_change.confirm(code, on)
	return code
