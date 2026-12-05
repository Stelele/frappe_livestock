"""Chick receipt → batch is born (spec §7.1).

A stocking-item row on a Purchase Receipt gets a Project, its first Batch and a brooder slot in
`before_submit` (`validate` only checks); on submit the batch's Production Plan and one Work Order per stage are made, and the
first stage's Work Order is submitted so its week Job Cards exist.
"""

import frappe
from frappe import _
from frappe.utils import add_days, cint, getdate

from frappe_livestock.livestock import housing, purchases
from frappe_livestock.livestock.naming import batch_code, ensure_batch, stage_batch_id


def template_for_stocking_item(item_code: str) -> str | None:
	return frappe.db.get_value("Livestock Template", {"stocking_item": item_code}, "name")


def _stocking_rows(doc) -> list:
	rows = []
	for row in doc.items:
		template = template_for_stocking_item(row.item_code)
		if template:
			rows.append((row, template))
	if len(rows) > 1:
		frappe.throw(_("A receipt can place only one batch: keep one stocking item row per receipt"))
	return rows


def _batch_project(row, template) -> str | None:
	"""The row's project when it is a batch of `template` (not some unrelated project)."""
	if row.project and frappe.db.get_value("Project", row.project, "livestock_template") == template:
		return row.project


def _clear_cancelled_placement(row, template) -> None:
	"""An amended receipt copies the cancelled batch's project/batch: treat the row as unplaced."""
	project = _batch_project(row, template)
	if project and frappe.db.get_value("Project", project, "livestock_status") == "Cancelled":
		row.project = None
		row.batch_no = None
		row.serial_and_batch_bundle = None


def _placed_qty(row) -> int:
	"""Birds a stocking row places: the one figure Project, Production Plan and Work Orders share."""
	return cint(row.stock_qty or row.qty)


def prepare_receipt(doc, method=None):
	"""validate: checks only. A draft save must not create anything or claim a slot."""
	if doc.is_return:
		return
	for row, template in _stocking_rows(doc):
		_clear_cancelled_placement(row, template)
		if not row.project:
			if _placed_qty(row) <= 0:
				frappe.throw(_("Row {0}: the stocking item quantity must be more than 0").format(row.idx))
			tpl = frappe.get_cached_doc("Livestock Template", template)
			housing.pick_free_slot(tpl.stages[0].house_role, doc.company, on_date=doc.posting_date)


def place_batch(doc, method=None):
	"""before_submit: create the batch's Project and -DOC Batch and claim its slot.

	Runs inside the submit transaction, so a later failure rolls all of it back.
	"""
	if doc.is_return:
		_refuse_growing_return(doc)
		return
	for row, template in _stocking_rows(doc):
		_clear_cancelled_placement(row, template)
		if not row.project:
			_place(doc, row, template)
			doc.flags.livestock_placed = row.project
			if doc.flags.livestock_purchase:
				_place_inputs(doc, row, template)


def _place_inputs(doc, stocking_row, template) -> None:
	"""A dashboard livestock purchase charges its feed and medicine to the batch its chicks start."""
	for row in doc.items:
		if row is not stocking_row and purchases.is_input_item(row.item_code, template):
			row.project = stocking_row.project
			row.warehouse = stocking_row.warehouse
	doc.reset_default_field_value("set_warehouse", "items", "warehouse")


def _refuse_growing_return(doc) -> None:
	"""A stage's Work Order is sized at placement: returned birds would break its loss == deaths."""
	for row in doc.items:
		template = template_for_stocking_item(row.item_code)
		project = template and _batch_project(row, template)
		if project and frappe.db.get_value("Project", project, "livestock_status") == "Growing":
			frappe.throw(_("Record dead-on-arrival chicks as mortality on the batch instead of a return."))


def _place(doc, row, template) -> None:
	tpl = frappe.get_cached_doc("Livestock Template", template)
	# pick the slot first: when none is free, nothing has been created yet
	slot = housing.pick_free_slot(tpl.stages[0].house_role, doc.company, on_date=doc.posting_date, lock=True)
	code = batch_code(tpl.batch_prefix, doc.posting_date)
	frappe.get_doc(
		{
			"doctype": "Project",
			"project_name": code,
			"company": doc.company,
			"expected_start_date": doc.posting_date,
			"livestock_template": template,
			"livestock_placement_date": doc.posting_date,
			"livestock_placed_qty": _placed_qty(row),
			"livestock_status": "Growing",
			"livestock_stage_idx": 0,
			"livestock_slot": slot,
			"livestock_receipt": doc.name,
		}
	).insert(set_name=code, ignore_permissions=True)
	housing.occupy(slot, code)
	row.project = code
	row.warehouse = slot
	_drop_typed_batch(row)
	row.use_serial_batch_fields = 1
	row.batch_no = ensure_batch(stage_batch_id(code, row.item_code, template), row.item_code, code)
	doc.reset_default_field_value("set_warehouse", "items", "warehouse")


def _drop_typed_batch(row) -> None:
	"""The batch number is the app's: discard one typed into ERPNext's Add Batch Nos dialog."""
	bundle = row.serial_and_batch_bundle
	row.serial_and_batch_bundle = None
	if bundle and frappe.db.get_value("Serial and Batch Bundle", bundle, "docstatus") == 0:
		frappe.delete_doc("Serial and Batch Bundle", bundle, ignore_permissions=True, force=True)


def on_receipt_submit(doc, method=None):
	if doc.is_return:
		return
	# only a batch placed by this very submit starts; copied or hand-set projects are left alone
	placed = doc.flags.livestock_placed
	for row, template in _stocking_rows(doc):
		if placed and row.project == placed:
			_start(doc, row, template, placed)


def _stage_start(placement, stage) -> str:
	return add_days(placement, (stage.start_week - 1) * 7)


def _start(doc, row, template, project) -> None:
	slot = row.warehouse
	tpl = frappe.get_cached_doc("Livestock Template", template)
	qty = _placed_qty(row)
	placement = getdate(doc.posting_date)
	plan = _make_plan(doc.company, project, tpl, qty, placement)
	_make_work_orders(plan, tpl, qty, placement, slot)
	frappe.db.set_value(
		"Project",
		project,
		{"livestock_production_plan": plan.name, "livestock_placed_qty": qty, "livestock_slot": slot},
	)


def _make_plan(company, project, tpl, qty, placement):
	"""The batch's plan record: the final stage as the assembly, earlier stages as sub-assemblies."""
	stages = tpl.stages
	final = stages[-1]
	plan = frappe.get_doc(
		{
			"doctype": "Production Plan",
			"company": company,
			"project": project,
			"posting_date": placement,
			"po_items": [
				{
					"temporary_name": "final",
					"item_code": final.stage_item,
					"bom_no": final.bom,
					"planned_qty": qty,
					"planned_start_date": _stage_start(placement, final),
					"stock_uom": _stock_uom(final.stage_item),
					"warehouse": tpl.selling_warehouse,
				}
			],
			"sub_assembly_items": [
				{
					"production_plan_item": "final",
					"production_item": stage.stage_item,
					"parent_item_code": stages[idx + 1].stage_item,
					"bom_no": stage.bom,
					"bom_level": len(stages) - 2 - idx,
					"qty": qty,
					"stock_uom": _stock_uom(stage.stage_item),
					"uom": _stock_uom(stage.stage_item),
					"schedule_date": _stage_start(placement, stage),
					"type_of_manufacturing": "In House",
				}
				for idx, stage in enumerate(stages[:-1])
			],
		}
	)
	plan.insert(ignore_permissions=True)
	plan.submit()
	return plan


def _stock_uom(item_code) -> str:
	return frappe.get_cached_value("Item", item_code, "stock_uom")


def _make_work_orders(plan, tpl, qty, placement, slot) -> None:
	"""One Work Order per stage, each tied to its plan row; the first stage starts now.

	Later stages' house slots are chosen at stage change (Task 7), so their source warehouse
	is left for then. The first stage's output target is provisional (its own slot): the stage
	change entry sets the real target.
	"""
	stages = tpl.stages
	sub_rows = list(plan.sub_assembly_items)
	for idx, stage in enumerate(stages):
		first, last = idx == 0, idx == len(stages) - 1
		wo = frappe.new_doc("Work Order")
		wo.update(
			{
				"company": plan.company,
				"production_item": stage.stage_item,
				"bom_no": stage.bom,
				"qty": qty,
				"stock_uom": _stock_uom(stage.stage_item),
				"project": plan.project,
				"production_plan": plan.name,
				"skip_transfer": 1,
				# each stage's WO is its own step: never explode earlier stages' BOMs into it
				"use_multi_level_bom": 0,
				"planned_start_date": _stage_start(placement, stage),
				"source_warehouse": slot if first else None,
				"wip_warehouse": slot if first else None,
				"fg_warehouse": tpl.selling_warehouse if last else (slot if first else None),
			}
		)
		if last:
			wo.production_plan_item = plan.po_items[0].name
		else:
			wo.production_plan_sub_assembly_item = sub_rows[idx].name
		wo.set_work_order_operations()
		# ERPNext wants a Work Order's sequence to start at 1; BOM rows carry the template week
		for position, op in enumerate(wo.operations, start=1):
			op.sequence_id = position
		if first:
			# each slot is its own Workstation, so concurrent batches never collide on time logs
			for op in wo.operations:
				op.workstation = slot
		wo.insert(ignore_permissions=True)
		if first:
			wo.submit()


def _receipt_projects(doc) -> list[str]:
	"""Batches this very receipt placed; another receipt hand-set to a batch's project is not one."""
	return [
		p
		for row, template in _stocking_rows(doc)
		if (p := _batch_project(row, template))
		and frappe.db.get_value("Project", p, "livestock_receipt") == doc.name
	]


def before_receipt_cancel(doc, method=None):
	if doc.is_return:
		return
	for project in _receipt_projects(doc):
		work_orders = frappe.get_all("Work Order", filters={"project": project}, pluck="name")
		if work_orders and frappe.db.exists(
			"Stock Entry", {"work_order": ["in", work_orders], "docstatus": 1}
		):
			frappe.throw(
				_("Batch {0} already has stage stock entries: cancel those before this receipt").format(
					project
				)
			)


def on_receipt_cancel(doc, method=None):
	if doc.is_return:
		return
	for project in _receipt_projects(doc):
		for name in frappe.get_all("Work Order", filters={"project": project, "docstatus": 1}, pluck="name"):
			wo = frappe.get_doc("Work Order", name)
			wo.flags.ignore_permissions = True
			wo.cancel()
		plan = frappe.db.get_value("Project", project, "livestock_production_plan")
		if plan and frappe.db.get_value("Production Plan", plan, "docstatus") == 1:
			plan_doc = frappe.get_doc("Production Plan", plan)
			plan_doc.flags.ignore_permissions = True
			plan_doc.cancel()  # also deletes its draft Work Orders
		for name in frappe.get_all("Work Order", filters={"project": project, "docstatus": 0}, pluck="name"):
			frappe.delete_doc("Work Order", name, ignore_permissions=True)

		frappe.db.set_value("Project", project, {"livestock_status": "Cancelled", "status": "Cancelled"})
		slot = frappe.db.get_value("Project", project, "livestock_slot")
		occupant, emptied = frappe.db.get_value(
			"Warehouse", slot, ["livestock_occupied_by", "livestock_last_emptied_on"]
		) or (None, None)
		if occupant == project:
			# the birds never really lived there: keep the slot's previous rest date
			housing.release(slot, emptied)
