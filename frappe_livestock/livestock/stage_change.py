"""Stage change: prepared automatically, confirmed with one tap (spec §7.4, §7.5).

`confirm` books the stage's Work Order Manufacture entry. Its process loss is what ERPNext adds up
from the week cards, i.e. exactly the logged deaths; input items (feed, medicine) in the batch's
slot up to the move's posting date are consumed into the survivors' valuation; any that arrived later
are transferred on to the batch's new location. The batch then moves to a new slot (or, after the
final stage, to the selling warehouse) and the next stage's Work Order starts.
"""

from datetime import datetime, time

import frappe
from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry
from erpnext.stock.doctype.batch.batch import get_batch_qty
from erpnext.stock.utils import get_stock_balance
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, today

from frappe_livestock.livestock import housing
from frappe_livestock.livestock.naming import ensure_batch, stage_batch_id
from frappe_livestock.livestock.purchases import current_location, is_input_item
from frappe_livestock.livestock.week_cards import close_card, deaths_in_card


def expected_date(placement, stage) -> str:
	"""The last day of the stage's last week."""
	return add_days(getdate(placement), cint(stage.end_week) * 7 - 1)


def due_batches(on_date: str, suggest_slots: bool = True) -> list[dict]:
	"""Growing batches whose stage move is due on `on_date`. Without `suggest_slots`, no free slot is
	looked up for them (`suggested_slot` is None), so the query count doesn't grow with due batches."""
	due = []
	for project in frappe.get_all(
		"Project",
		filters={"livestock_status": "Growing"},
		fields=["name", "company", "livestock_template", "livestock_placement_date", "livestock_stage_idx"],
		order_by="livestock_placement_date, name",
	):
		stages = frappe.get_cached_doc("Livestock Template", project.livestock_template).stages
		idx = cint(project.livestock_stage_idx)
		if idx >= len(stages):
			continue
		stage = stages[idx]
		expected = expected_date(project.livestock_placement_date, stage)
		if getdate(on_date) < getdate(expected):
			continue
		next_role = stages[idx + 1].house_role if idx + 1 < len(stages) else None
		due.append(
			{
				"project": project.name,
				"stage_idx": idx,
				"from_item": stage.from_item,
				"to_item": stage.stage_item,
				"expected_date": expected,
				"next_role": next_role,
				"suggested_slot": housing.free_slot(next_role, project.company)
				if next_role and suggest_slots
				else None,
			}
		)
	return due


def confirm(project: str, posting_date: str, slot: str | None = None, request_key: str | None = None) -> str:
	"""Book the move of `project` to its next stage; returns the Manufacture Stock Entry name.

	All of it, or none of it: any failure rolls back to before the call. `request_key` is the
	dashboard's retry key, stored on the Manufacture entry (spec §13.2).
	"""
	save_point = "livestock_stage_change"
	frappe.db.savepoint(save_point)
	try:
		name = _confirm(project, posting_date, slot, request_key)
	except Exception:
		frappe.db.rollback(save_point=save_point)
		raise
	frappe.db.release_savepoint(save_point)
	return name


def _confirm(project: str, posting_date: str, slot: str | None, request_key: str | None = None) -> str:
	batch = frappe.get_doc("Project", project)
	if batch.livestock_status != "Growing":
		frappe.throw(_("Batch {0} is not growing").format(project))
	if getdate(posting_date) > getdate(today()):
		frappe.throw(_("A stage move cannot be booked for a future date"))
	tpl = frappe.get_cached_doc("Livestock Template", batch.livestock_template)
	idx = cint(batch.livestock_stage_idx)
	if not 0 <= idx < len(tpl.stages):
		frappe.throw(
			_("Batch {0} is at stage {1}, which template {2} does not have").format(project, idx, tpl.name)
		)
	stage = tpl.stages[idx]
	next_stage = tpl.stages[idx + 1] if idx + 1 < len(tpl.stages) else None
	old_slot = batch.livestock_slot
	# choose where the birds go first: when nowhere is free, nothing has been touched yet
	target = (
		_target_slot(next_stage.house_role, batch.company, slot, posting_date)
		if next_stage
		else tpl.selling_warehouse
	)

	wo = frappe.db.get_value(
		"Work Order",
		{"project": project, "production_item": stage.stage_item, "docstatus": 1},
		["name", "qty"],
		as_dict=True,
	)
	if not wo:
		frappe.throw(_("Batch {0} has no submitted Work Order for {1}").format(project, stage.stage_item))

	# checked before any card is closed: a card with every bird dead cannot be completed
	if cint(wo.qty) - _stage_deaths(wo.name) <= 0:
		frappe.throw(_("No birds are alive in batch {0}: there is nothing to move").format(project))

	_close_open_cards(wo.name, posting_date)
	location = current_location(project)
	entry = _manufacture_entry(batch, tpl, stage, wo, posting_date, target, location)
	entry.livestock_request_key = request_key
	entry.insert(ignore_permissions=True)
	_check_loss(entry, wo)
	entry.submit()
	# feed and medicine that arrived in the old slot after the move belong to the next stage
	_carry_later_inputs(batch, tpl.name, location, target)

	if next_stage:
		housing.release(old_slot, on_date=posting_date)
		housing.occupy(target, project)
		_start_next_stage(project, next_stage, tpl, target, cint(round(flt(_fg_row(entry).transfer_qty))))
		frappe.db.set_value("Project", project, {"livestock_stage_idx": idx + 1, "livestock_slot": target})
	else:
		# the grow-house slot stays occupied until sell-out empties it
		frappe.db.set_value(
			"Project",
			project,
			{"livestock_stage_idx": idx + 1, "livestock_slot": None, "livestock_status": "Selling"},
		)
	return entry.name


def _target_slot(role: str, company: str, slot: str | None, on_date: str | None = None) -> str:
	if not slot:
		return housing.pick_free_slot(role, company, on_date=on_date, lock=True)
	if slot not in housing.slots_for_role(role, company):
		frappe.throw(_("{0} is not a slot of house role {1}").format(slot, role))
	if frappe.db.get_value("Warehouse", slot, "livestock_occupied_by", for_update=True):
		frappe.throw(_("Slot {0} is occupied").format(slot))
	if on_date and (conflict := housing.slot_history_conflict(slot, on_date)):
		frappe.throw(
			_("Side {0} still holds {1}'s timeline until {2}: birds cannot move there on {3}").format(
				slot, conflict["project"], getdate(conflict["end"]), getdate(on_date)
			),
			frappe.ValidationError,
		)
	return slot


def _stage_deaths(work_order: str) -> int:
	"""Deaths logged on the stage's week cards, open or closed."""
	return sum(
		deaths_in_card(frappe.get_doc("Job Card", name))
		for name in frappe.get_all(
			"Job Card", filters={"work_order": work_order, "docstatus": ["<", 2]}, pluck="name"
		)
	)


def _close_open_cards(work_order: str, posting_date: str) -> None:
	end_of_day = datetime.combine(getdate(posting_date), time(23, 59, 59))
	for name in frappe.get_all(
		"Job Card",
		filters={"work_order": work_order, "docstatus": 0},
		pluck="name",
		order_by="sequence_id, name",
	):
		close_card(name, on=end_of_day)


def _manufacture_entry(batch, tpl, stage, wo, posting_date, target, location):
	entry = frappe.get_doc(make_stock_entry(wo.name, "Manufacture", qty=wo.qty))
	entry.set_posting_time = 1
	entry.posting_date = posting_date
	if getdate(posting_date) < getdate(today()):
		# a backdated move happened by the end of its day: count everything in the slot that day
		entry.posting_time = "23:59:59"
	code, template = batch.name, tpl.name
	for row in entry.items:
		if row.is_finished_item:
			row.t_warehouse = target
			row.use_serial_batch_fields = 1
			row.serial_and_batch_bundle = None
			row.batch_no = ensure_batch(
				stage_batch_id(code, stage.stage_item, template), stage.stage_item, code
			)
		elif row.item_code == stage.from_item:
			row.use_serial_batch_fields = 1
			row.serial_and_batch_bundle = None
			row.batch_no = stage_batch_id(code, stage.from_item, template)
	for item_code, qty, batch_no in _inputs_in(location, template, posting_date, entry.posting_time):
		uom = frappe.get_cached_value("Item", item_code, "stock_uom")
		entry.append(
			"items",
			{
				"item_code": item_code,
				"s_warehouse": location,
				"qty": qty,
				"transfer_qty": qty,
				"uom": uom,
				"stock_uom": uom,
				"conversion_factor": 1,
				"use_serial_batch_fields": 1 if batch_no else 0,
				"batch_no": batch_no,
			},
		)
	return entry


def _inputs_in(location: str, template: str, posting_date=None, posting_time=None) -> list[tuple]:
	"""(item, qty, batch) for every input item held in the batch's location (one batch per slot).

	With `posting_date`, the stock held then: a backdated move never consumes stock that came later.
	"""
	as_of = {"posting_date": posting_date, "posting_time": posting_time} if posting_date else {}
	rows = []
	for item_code in frappe.get_all(
		"Bin", filters={"warehouse": location}, pluck="item_code", order_by="item_code", distinct=True
	):
		if not is_input_item(item_code, template):
			continue
		if frappe.get_cached_value("Item", item_code, "has_batch_no"):
			for row in get_batch_qty(warehouse=location, item_code=item_code, **as_of):
				if flt(row.qty) > 0:
					rows.append((item_code, flt(row.qty), row.batch_no))
		else:
			if as_of:
				qty = flt(get_stock_balance(item_code, location, posting_date, posting_time))
			else:
				qty = flt(
					frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": location}, "actual_qty")
				)
			if qty > 0:
				rows.append((item_code, qty, None))
	return rows


def _carry_later_inputs(batch, template: str, location: str, target: str) -> str | None:
	"""Transfer whatever input stock is still in the old location to the batch's new one."""
	rows = _inputs_in(location, template)
	if not rows or location == target:
		return None
	entry = frappe.get_doc(
		{
			"doctype": "Stock Entry",
			"stock_entry_type": "Material Transfer",
			"purpose": "Material Transfer",
			"company": batch.company,
			"project": batch.name,
			"items": [
				{
					"item_code": item_code,
					"qty": qty,
					"s_warehouse": location,
					"t_warehouse": target,
					"project": batch.name,
					"use_serial_batch_fields": 1 if batch_no else 0,
					"batch_no": batch_no,
				}
				for item_code, qty, batch_no in rows
			],
		}
	)
	entry.insert(ignore_permissions=True)
	entry.submit()
	return entry.name


def _fg_row(entry):
	return next(row for row in entry.items if row.is_finished_item)


def _check_loss(entry, wo) -> None:
	"""Loss is logged mortality and nothing else (owner decision 6)."""
	deaths = sum(
		deaths_in_card(frappe.get_doc("Job Card", name))
		for name in frappe.get_all("Job Card", filters={"work_order": wo.name, "docstatus": 1}, pluck="name")
	)
	fg_row = _fg_row(entry)
	loss_precision = entry.precision("process_loss_qty") or 3
	fg_precision = fg_row.precision("transfer_qty") or 3
	fg_qty = flt(fg_row.transfer_qty)
	if flt(entry.process_loss_qty, loss_precision) != flt(deaths, loss_precision) or flt(
		fg_qty, fg_precision
	) != flt(flt(wo.qty) - deaths, fg_precision):
		frappe.throw(
			_("Stage loss {0} and output {1} do not match the {2} logged deaths of {3} birds").format(
				entry.process_loss_qty, fg_qty, deaths, wo.qty
			)
		)


def _start_next_stage(project, next_stage, tpl, slot, alive) -> None:
	name = frappe.db.get_value(
		"Work Order", {"project": project, "production_item": next_stage.stage_item, "docstatus": 0}
	)
	if not name:
		frappe.throw(_("Batch {0} has no draft Work Order for {1}").format(project, next_stage.stage_item))
	wo = frappe.get_doc("Work Order", name)
	is_last = next_stage.name == tpl.stages[-1].name
	wo.update(
		{
			"qty": alive,
			# ERPNext clears wip_warehouse on skip-transfer WOs, so the source slot is the location
			"source_warehouse": slot,
			# the next move's slot is chosen at its own confirm: provisional target, as at birth
			"fg_warehouse": tpl.selling_warehouse if is_last else slot,
		}
	)
	for row in wo.required_items:
		row.source_warehouse = slot
	for op in wo.operations:
		op.workstation = slot
	wo.flags.ignore_permissions = True
	wo.save()
	wo.submit()


def refuse_stage_cancel(doc, method=None):
	"""Stock Entry before_cancel: a booked stage move is final (the Project's stage and slot moved on).

	Sell-out and selling-mortality Material Issues are ordinary entries and may still be cancelled.
	"""
	if doc.purpose != "Manufacture" or not doc.work_order or doc.flags.livestock_allow_cancel:
		return
	project = frappe.db.get_value("Work Order", doc.work_order, "project")
	if project and frappe.db.get_value("Project", project, "livestock_template"):
		frappe.throw(_("Stage moves can't be undone by cancelling; contact your administrator."))


def move_preview(project: str, on_date: str) -> dict | None:
	"""What confirming the batch's due move would book, or None when no move is due.

	`alive` is the stage's birds less its logged deaths; `stage_deaths` is the loss the move books;
	`inputs` are the feed and medicine in the batch's slot that the move consumes.
	"""
	due = next((d for d in due_batches(on_date) if d["project"] == project), None)
	if not due:
		return None
	batch = frappe.db.get_value("Project", project, ["company", "livestock_template"], as_dict=True)
	wo = frappe.db.get_value(
		"Work Order",
		{"project": project, "production_item": due["to_item"], "docstatus": 1},
		["name", "qty"],
		as_dict=True,
	)
	stage_deaths = _stage_deaths(wo.name) if wo else 0
	free_slots = []
	if due["next_role"]:
		free_slots = [
			slot
			for slot in housing.slots_for_role(due["next_role"], batch.company)
			if not frappe.db.get_value("Warehouse", slot, "livestock_occupied_by")
		]
	inputs = {}
	for item_code, qty, _batch_no in _inputs_in(current_location(project), batch.livestock_template):
		inputs[item_code] = inputs.get(item_code, 0) + qty
	return {
		**due,
		"alive": cint(wo.qty if wo else 0) - stage_deaths,
		"stage_deaths": stage_deaths,
		"free_slots": free_slots,
		"inputs": [
			{"item_code": item, "qty": qty, "uom": frappe.get_cached_value("Item", item, "stock_uom")}
			for item, qty in inputs.items()
		],
	}
