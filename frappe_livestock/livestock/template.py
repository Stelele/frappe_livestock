import erpnext
import frappe
from frappe import _

WORKSTATION_TYPE = "Livestock House"


def week_operation_name(template: str, week: int) -> str:
	return f"{template} W{week:02d}"


def validate_stages(template_doc) -> None:
	if not template_doc.stages:
		frappe.throw(_("A livestock template needs at least one stage"))
	if not template_doc.stocking_item:
		frappe.throw(_("Set the stocking item the batch starts from"))
	if not frappe.db.get_value("Item", template_doc.stocking_item, "has_batch_no"):
		frappe.throw(
			_("Stocking item {0} must be batch tracked (tick Has Batch No on the Item)").format(
				template_doc.stocking_item
			)
		)
	previous = None
	for stage in template_doc.stages:
		if stage.start_week < 1:
			frappe.throw(_("Row {0}: start week must be 1 or more").format(stage.idx))
		if stage.end_week < stage.start_week:
			frappe.throw(_("Row {0}: end week cannot be before start week").format(stage.idx))
		if previous is None:
			if stage.start_week != 1:
				frappe.throw(_("Row {0}: the first stage must start in week 1").format(stage.idx))
			if stage.from_item != template_doc.stocking_item:
				frappe.throw(_("Row {0}: first stage must start from the stocking item").format(stage.idx))
		else:
			if stage.start_week != previous.end_week + 1:
				frappe.throw(_("Row {0}: stage weeks must be contiguous").format(stage.idx))
			if stage.from_item != previous.stage_item:
				frappe.throw(_("Row {0}: From Item must be the previous stage item").format(stage.idx))
		if not frappe.db.get_value("Item", stage.stage_item, "has_batch_no"):
			frappe.throw(
				_("Row {0}: stage item {1} must be batch tracked").format(stage.idx, stage.stage_item)
			)
		previous = stage
	covered = {w for s in template_doc.stages for w in range(s.start_week, s.end_week + 1)}
	for row in template_doc.week_tasks:
		if row.week not in covered:
			frappe.throw(_("Week task row {0}: week {1} is not inside any stage").format(row.idx, row.week))


def ensure_workstation_type() -> str:
	if not frappe.db.exists("Workstation Type", WORKSTATION_TYPE):
		frappe.get_doc(
			{"doctype": "Workstation Type", "workstation_type": WORKSTATION_TYPE, "hour_rate": 0}
		).insert(ignore_permissions=True)
	return WORKSTATION_TYPE


def ensure_week_operations(template_doc) -> None:
	tasks = {}
	for row in sorted(template_doc.week_tasks, key=lambda r: (r.week, r.idx)):
		tasks.setdefault(row.week, []).append(row.task)
	weeks = [w for s in template_doc.stages for w in range(s.start_week, s.end_week + 1)]
	for week in sorted(set(weeks)):
		name = week_operation_name(template_doc.name, week)
		description = "\n".join(tasks.get(week, [])) or name
		if frappe.db.exists("Operation", name):
			frappe.db.set_value("Operation", name, "description", description)
		else:
			frappe.get_doc(
				{"doctype": "Operation", "__newname": name, "name": name, "description": description}
			).insert(ignore_permissions=True)


def _signature(stage, template_doc):
	return (
		stage.stage_item,
		[(stage.from_item, 1)],
		[(week_operation_name(template_doc.name, w), w) for w in range(stage.start_week, stage.end_week + 1)],
	)


def _bom_signature(bom):
	return (
		bom.item,
		[(r.item_code, r.qty) for r in bom.items],
		[(r.operation, r.sequence_id) for r in bom.operations],
	)


def _company() -> str | None:
	"""The livestock company, never the saving user's own default."""
	return (
		frappe.db.get_single_value("Livestock Settings", "company")
		or erpnext.get_default_company()
		or frappe.db.get_value("Company", {}, "name")
	)


def _make_bom(stage, template_doc):
	company = _company()
	if not company:
		frappe.throw(_("Set the company in Livestock Settings before saving a livestock template"))
	bom = frappe.get_doc(
		{
			"doctype": "BOM",
			"item": stage.stage_item,
			"quantity": 1,
			"company": company,
			"with_operations": 1,
			"is_active": 1,
			"is_default": 1,
			"items": [{"item_code": stage.from_item, "qty": 1}],
			"operations": [
				{
					"operation": week_operation_name(template_doc.name, w),
					"sequence_id": w,
					"workstation_type": WORKSTATION_TYPE,
					"time_in_mins": 1,
					"hour_rate": 0,
				}
				for w in range(stage.start_week, stage.end_week + 1)
			],
		}
	)
	bom.insert(ignore_permissions=True)
	bom.submit()
	return bom.name


def sync_template(template_doc) -> None:
	ensure_workstation_type()
	ensure_week_operations(template_doc)
	for stage in template_doc.stages:
		wanted = _signature(stage, template_doc)
		current = stage.bom
		if current and frappe.db.get_value("BOM", current, ["docstatus", "is_active"]) == (1, 1):
			if _bom_signature(frappe.get_doc("BOM", current)) == wanted:
				continue
		new = _make_bom(stage, template_doc)
		if current and current != new:
			# superseded, not retired: batches already growing keep using it in their Work Orders
			frappe.db.set_value("BOM", current, "is_default", 0)
		stage.bom = new
		frappe.db.set_value("Livestock Template Stage", stage.name, "bom", new)
