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

	Simplification: a bundle row is never split, so a row spanning two batches is attributed to one.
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


def _final_items() -> set[str]:
	items = set()
	for template in frappe.get_all("Livestock Template", pluck="name"):
		stages = frappe.get_cached_doc("Livestock Template", template).stages
		if stages:
			items.add(stages[-1].stage_item)
	return items


def _fifo_batches(item_code: str, warehouse: str) -> list[tuple[str, str, float]]:
	"""(batch, project, qty) of the livestock batches of `item_code` in `warehouse`, oldest first."""
	batches = []
	for batch in frappe.get_all(
		"Batch",
		filters={"item": item_code, "livestock_project": ["is", "set"]},
		fields=["name", "livestock_project"],
	):
		qty = flt(get_batch_qty(batch_no=batch.name, warehouse=warehouse))
		if qty > 0:
			placed = frappe.db.get_value("Project", batch.livestock_project, "livestock_placement_date")
			batches.append((str(placed or ""), batch.name, batch.livestock_project, qty))
	return [(name, project, qty) for _placed, name, project, qty in sorted(batches)]


def _pick_fifo(doc, row, used: dict) -> bool:
	"""Give an unpicked row the oldest batch with birds; split it when one batch is not enough.

	ERPNext only auto-picks the outward batch on submit, after the ledger rows' project is fixed, so
	the pick happens here. Returns True when rows were changed.
	"""
	factor = flt(row.conversion_factor) or 1
	wanted = need = flt(row.qty) * factor
	target, changed = row, False
	for batch_no, project, qty in _fifo_batches(row.item_code, row.warehouse):
		free = qty - used.get(batch_no, 0)
		if free <= 0:
			continue
		take = min(free, need)
		if target is None:
			target = doc.append("items", frappe.copy_doc(row))
		target.update(
			{
				"batch_no": batch_no,
				"use_serial_batch_fields": 1,
				"project": project,
				"qty": take / factor,
				"stock_qty": take,
			}
		)
		used[batch_no] = used.get(batch_no, 0) + take
		need -= take
		target, changed = None, True
		if need <= 0:
			break
	if need > 0:
		# say so now, while the cashier is still at the counter, not as a batch error on submit
		frappe.throw(
			_("Only {0} of {1} available in {2}, but {3} are being sold").format(
				f"{wanted - need:,.0f}", row.item_code, row.warehouse, f"{wanted:,.0f}"
			)
		)
	return changed


def stamp_project(doc, method=None):
	"""validate on POS Invoice / Sales Invoice: each livestock-batch row takes its batch's Project.

	A final-stage row without a batch is first given one, oldest batch first (FIFO), but only when the
	invoice moves stock (Update Stock set, on a POS Invoice or a Sales Invoice).
	"""
	rows = list(doc.get("items") or [])
	picks = cint(doc.get("update_stock"))
	used, final_items, changed = {}, None, False
	for row in rows:
		batch_no = _row_batch(row)
		if batch_no:
			used[batch_no] = used.get(batch_no, 0) + flt(row.get("stock_qty") or row.get("qty"))
	for row in rows:
		if (
			picks
			and not _row_batch(row)
			and row.get("item_code")
			and row.get("warehouse")
			and flt(row.get("qty")) > 0
		):
			if final_items is None:
				final_items = _final_items()
			if row.item_code in final_items:
				changed |= _pick_fifo(doc, row, used)
		batch_no = _row_batch(row)
		project = batch_no and frappe.db.get_value("Batch", batch_no, "livestock_project")
		if project:
			row.project = project
	if changed:
		doc.calculate_taxes_and_totals()


def _selling_context(project: str):
	"""(template doc, final stage batch, selling warehouse) of a Selling batch."""
	status, template = frappe.db.get_value("Project", project, ["livestock_status", "livestock_template"])
	if status != "Selling":
		frappe.throw(_("Batch {0} is not selling").format(project))
	tpl = frappe.get_cached_doc("Livestock Template", template)
	if not tpl.stages:
		frappe.throw(_("Template {0} has no stages").format(tpl.name))
	final_item = tpl.stages[-1].stage_item
	return tpl, final_item, stage_batch_id(project, final_item, tpl.name)


def _birds_left(batch_no: str, warehouse: str) -> float:
	return flt(get_batch_qty(batch_no=batch_no, warehouse=warehouse))


def _issue(
	project: str,
	posting_date: str,
	warehouse: str,
	rows: list[dict],
	remarks: str | None,
	request_key: str | None = None,
) -> str:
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
			"livestock_request_key": request_key,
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


def log_selling_mortality(
	project: str, qty: int, posting_date: str, reason: str | None = None, request_key: str | None = None
) -> str:
	"""Book `qty` deaths of a Selling batch as a Material Issue; returns the Stock Entry name.

	`request_key` is the dashboard's retry key, stored on the entry (spec §13.2)."""
	tpl, final_item, batch_no = _selling_context(project)
	if flt(qty) != cint(qty):
		frappe.throw(_("Deaths must be a whole number"))
	qty = cint(qty)
	if qty <= 0:
		frappe.throw(_("Deaths must be more than 0"))
	alive = _birds_left(batch_no, tpl.selling_warehouse)
	if qty > alive:
		frappe.throw(
			_("Batch {0} has only {1} birds left, cannot log {2} deaths").format(project, alive, qty)
		)
	name = _issue(
		project,
		posting_date,
		tpl.selling_warehouse,
		[{"item_code": final_item, "qty": qty, "batch_no": batch_no}],
		reason,
		request_key,
	)
	if _birds_left(batch_no, tpl.selling_warehouse) <= 0:
		_try_sell_out(project, posting_date)
	return name


def selling_input_balance(project: str) -> list[dict]:
	"""Input items (feed, medicine) still held in the selling warehouse for `project`, per batch.

	The selling warehouse is shared by every Selling batch; the stock ledger's project column is
	what keeps them apart (receipts with the project, minus issues with it). A batch-tracked item's
	ledger rows carry their batches in a Serial and Batch Bundle.
	"""
	template = frappe.db.get_value("Project", project, "livestock_template")
	warehouse = frappe.db.get_value("Livestock Template", template, "selling_warehouse")
	rows = frappe.db.sql(
		"""
		select sle.item_code, coalesce(sbe.batch_no, nullif(sle.batch_no, '')) as batch_no,
			sum(coalesce(sbe.qty, sle.actual_qty)) as qty
		from `tabStock Ledger Entry` sle
		left join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		where sle.project = %(project)s and sle.warehouse = %(warehouse)s and sle.is_cancelled = 0
		group by sle.item_code, coalesce(sbe.batch_no, nullif(sle.batch_no, ''))
		order by sle.item_code, batch_no
		""",
		{"project": project, "warehouse": warehouse},
		as_dict=True,
	)
	return [
		{"item_code": row.item_code, "batch_no": row.batch_no, "qty": flt(row.qty)}
		for row in rows
		if flt(row.qty) > 0 and is_input_item(row.item_code, template)
	]


def _on_hand(item_code: str, batch_no: str | None, warehouse: str) -> float:
	if batch_no:
		return flt(get_batch_qty(batch_no=batch_no, warehouse=warehouse))
	return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty"))


def sell_out(project: str, on_date: str) -> None:
	"""Write off the batch's Selling-phase inputs, complete the Project and free its grow slot.

	Idempotent: a batch that is no longer Selling is left alone.
	"""
	if frappe.db.get_value("Project", project, "livestock_status") != "Selling":
		return
	template = frappe.db.get_value("Project", project, "livestock_template")
	warehouse = frappe.db.get_value("Livestock Template", template, "selling_warehouse")
	inputs = []
	for row in selling_input_balance(project):
		# never issue more than is physically there (another batch may have used shared stock)
		qty = min(row["qty"], _on_hand(row["item_code"], row["batch_no"], warehouse))
		if qty > 0:
			inputs.append({**row, "qty": qty})
	if inputs:
		_issue(project, on_date, warehouse, inputs, _("Selling-phase inputs of {0}").format(project))
	frappe.db.set_value(
		"Project",
		project,
		{"livestock_status": "Completed", "status": "Completed", "livestock_ended_on": on_date},
	)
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
			_try_sell_out(project, doc.posting_date)


def retry_sell_out(project: str, on_date: str) -> bool:
	"""Sell out a Selling batch that has no birds left; True when it ended up completed."""
	if frappe.db.get_value("Project", project, "livestock_status") != "Selling":
		return False
	tpl, _final_item, batch_no = _selling_context(project)
	if _birds_left(batch_no, tpl.selling_warehouse) > 0:
		return False
	_try_sell_out(project, on_date)
	return frappe.db.get_value("Project", project, "livestock_status") == "Completed"


def _try_sell_out(project: str, on_date: str) -> None:
	"""Sell out, but never let a write-off failure undo the sale or death that emptied the batch.

	On failure the batch stays Selling, the error is logged and the user is told.
	"""
	save_point = "livestock_sell_out"
	frappe.db.savepoint(save_point)
	try:
		sell_out(project, on_date)
	except Exception:
		frappe.db.rollback(save_point=save_point)
		frappe.log_error(title=f"Livestock sell-out failed for {project}")
		frappe.msgprint(
			_("Batch {0} has no birds left, but closing it failed; it stays Selling. See Error Log.").format(
				project
			),
			alert=True,
		)
		return
	frappe.db.release_savepoint(save_point)
