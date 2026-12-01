"""Selling phase: live birds sold at the shop (spec §7.4 final stage, §7.5, §7.6).

Sales rows get the batch's Project in validate, before the stock ledger is written, so revenue and
cost of goods land on the batch. Deaths while Selling are a Material Issue against the project (no
Work Order is open then). When the batch's final-stage stock reaches 0 the batch is sold out: feed
and medicine bought for it while Selling are issued against the project (owner decision 13), the
Project is completed and its grow slot is released.
"""

import frappe
from erpnext.stock.doctype.batch.batch import get_batch_qty
from frappe import _
from frappe.utils import cint, flt

from frappe_livestock.livestock import housing
from frappe_livestock.livestock.naming import stage_batch_id
from frappe_livestock.livestock.purchases import is_input_item


def _row_batch(row) -> str | None:
	"""The row's batch; for a bundle drawing from several batches, the one giving the most qty.

	Simplification: a row is never split, so a row spanning two batches is attributed to one.
	"""
	if row.get("batch_no"):
		return row.batch_no
	if not row.get("serial_and_batch_bundle"):
		return None
	entries = frappe.get_all(
		"Serial and Batch Entry",
		filters={"parent": row.serial_and_batch_bundle, "batch_no": ["is", "set"]},
		fields=["batch_no", "qty"],
	)
	if not entries:
		return None
	return max(entries, key=lambda e: abs(flt(e.qty))).batch_no


def stamp_project(doc, method=None):
	"""validate on POS Invoice / Sales Invoice: each livestock-batch row takes its batch's Project."""
	for row in doc.get("items") or []:
		batch_no = _row_batch(row)
		project = batch_no and frappe.db.get_value("Batch", batch_no, "livestock_project")
		if project:
			row.project = project


def _selling_context(project: str):
	"""(template doc, final stage batch, selling warehouse) of a Selling batch."""
	status, template = frappe.db.get_value("Project", project, ["livestock_status", "livestock_template"])
	if status != "Selling":
		frappe.throw(_("Batch {0} is not selling").format(project))
	tpl = frappe.get_cached_doc("Livestock Template", template)
	final_item = tpl.stages[-1].stage_item
	return tpl, final_item, stage_batch_id(project, final_item, tpl.name)


def _birds_left(batch_no: str, warehouse: str) -> float:
	return flt(get_batch_qty(batch_no=batch_no, warehouse=warehouse))


def _issue(project: str, posting_date: str, warehouse: str, rows: list[dict], remarks: str | None) -> str:
	entry = frappe.get_doc(
		{
			"doctype": "Stock Entry",
			"stock_entry_type": "Material Issue",
			"purpose": "Material Issue",
			"company": frappe.db.get_value("Project", project, "company"),
			"project": project,
			"set_posting_time": 1,
			"posting_date": posting_date,
			"remarks": remarks,
			"items": [
				{
					"item_code": row["item_code"],
					"qty": row["qty"],
					"s_warehouse": warehouse,
					"project": project,
					"use_serial_batch_fields": 1 if row.get("batch_no") else 0,
					"batch_no": row.get("batch_no"),
				}
				for row in rows
			],
		}
	)
	entry.insert(ignore_permissions=True)
	entry.submit()
	return entry.name


def log_selling_mortality(project: str, qty: int, posting_date: str, reason: str | None = None) -> str:
	"""Book `qty` deaths of a Selling batch as a Material Issue; returns the Stock Entry name."""
	tpl, final_item, batch_no = _selling_context(project)
	qty = cint(qty)
	if qty <= 0:
		frappe.throw(_("Deaths must be more than 0"))
	alive = _birds_left(batch_no, tpl.selling_warehouse)
	if qty > alive:
		frappe.throw(
			_("Batch {0} has only {1} birds left, cannot log {2} deaths").format(project, alive, qty)
		)
	return _issue(
		project,
		posting_date,
		tpl.selling_warehouse,
		[{"item_code": final_item, "qty": qty, "batch_no": batch_no}],
		reason,
	)


def selling_input_balance(project: str) -> list[dict]:
	"""Input items (feed, medicine) still held in the selling warehouse for `project`.

	The selling warehouse is shared by every Selling batch; the stock ledger's project column is
	what keeps them apart (receipts with the project, minus issues with it).
	"""
	template = frappe.db.get_value("Project", project, "livestock_template")
	warehouse = frappe.db.get_value("Livestock Template", template, "selling_warehouse")
	rows = frappe.get_all(
		"Stock Ledger Entry",
		filters={"project": project, "warehouse": warehouse, "is_cancelled": 0},
		fields=["item_code", {"SUM": "actual_qty", "as": "qty"}],
		group_by="item_code",
		order_by="item_code",
	)
	return [
		{"item_code": row.item_code, "qty": flt(row.qty)}
		for row in rows
		if flt(row.qty) > 0 and is_input_item(row.item_code, template)
	]


def sell_out(project: str, on_date: str) -> None:
	"""Write off the batch's Selling-phase inputs, complete the Project and free its grow slot.

	Idempotent: a batch that is no longer Selling is left alone.
	"""
	if frappe.db.get_value("Project", project, "livestock_status") != "Selling":
		return
	template = frappe.db.get_value("Project", project, "livestock_template")
	warehouse = frappe.db.get_value("Livestock Template", template, "selling_warehouse")
	inputs = selling_input_balance(project)
	if inputs:
		_issue(project, on_date, warehouse, inputs, _("Selling-phase inputs of {0}").format(project))
	frappe.db.set_value("Project", project, {"livestock_status": "Completed", "status": "Completed"})
	for slot in frappe.get_all("Warehouse", filters={"livestock_occupied_by": project}, pluck="name"):
		housing.release(slot, on_date=on_date)


def check_sell_out(doc, method=None):
	"""on_submit of POS Invoice / Sales Invoice: complete every touched batch that has no birds left."""
	projects = sorted({row.project for row in doc.get("items") or [] if row.get("project")})
	for project in projects:
		if frappe.db.get_value("Project", project, "livestock_status") != "Selling":
			continue
		tpl, _final_item, batch_no = _selling_context(project)
		if _birds_left(batch_no, tpl.selling_warehouse) <= 0:
			sell_out(project, doc.posting_date)
