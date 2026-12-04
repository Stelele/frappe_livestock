import erpnext
import frappe
from frappe import _
from frappe.utils import cint, flt, fmt_money, formatdate, getdate, today

from frappe_livestock.livestock import housing, purchases, selling, stage_change, week_cards
from frappe_livestock.livestock.metrics import batch_metrics

ROLES = {"Purchase User", "Purchase Manager", "Stock User", "Manufacturing User", "System Manager"}
STAGE_CHANGE_ROLES = {"Manufacturing User", "Stock Manager", "System Manager"}
UI_ROLES = {"Manufacturing User", "Manufacturing Manager", "Stock User", "System Manager"}

STATUS_COLOURS = {"Growing": "blue", "Selling": "green", "Completed": "gray", "Cancelled": "red"}
WEEK_COLOURS = {"Open": "orange", "Closed": "green", "Upcoming": "gray"}


def _require(roles: set[str]) -> None:
	if not roles.intersection(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)


def _require_project(project: str, ptype: str) -> None:
	"""Per-batch permission: User Permissions and sharing on the Project apply here too."""
	frappe.has_permission("Project", ptype, project, throw=True)


def _company() -> str:
	return frappe.db.get_single_value("Livestock Settings", "company") or erpnext.get_default_company()


def livestock_ui(bootinfo) -> None:
	"""extend_bootinfo: whether the user may open the batch view (the Project form checks this)."""
	bootinfo.livestock_ui = bool(UI_ROLES.intersection(frappe.get_roles()))
	# receipts skip ERPNext's Add Batch Nos dialog for these: the app numbers their batches itself.
	# Only receipt makers need them; they may not be allowed to read Livestock Template.
	if frappe.has_permission("Purchase Receipt", "create"):
		bootinfo.livestock_stocking_items = frappe.get_all(
			"Livestock Template", pluck="stocking_item", ignore_permissions=True
		)


@frappe.whitelist()
def active_batches() -> list[dict]:
	_require(ROLES)
	return _readable_batches()


def _readable_batches() -> list[dict]:
	"""Active batches the user may read (User Permissions and sharing on Project apply)."""
	return [
		row
		for row in purchases.active_batches(_company())
		if frappe.has_permission("Project", "read", row["project"])
	]


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def project_query(doctype, txt, searchfield, start, page_len, filters):
	"""Link query for a purchase row's project: batches (with label) for input items, else ordinary projects."""
	if not frappe.has_permission("Project", "read"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	filters = frappe.parse_json(filters) if isinstance(filters, str) else (filters or {})
	if purchases.is_input_item_any(filters.get("item_code")):
		company = _company()
		needle = (txt or "").lower()
		rows = [
			(b["project"], b["label"])
			for b in purchases.active_batches(company)
			if needle in b["label"].lower() and frappe.has_permission("Project", "read", b["project"])
		]
		return rows[int(start) : int(start) + int(page_len)]
	like = f"%{txt}%"
	return frappe.get_list(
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
	_require_project(project, "write")
	return stage_change.confirm(project, posting_date, slot or None)


@frappe.whitelist(methods=["POST"])
def log_mortality(project: str, qty: int, reason: str | None = None, posting_date: str | None = None) -> dict:
	"""Record deaths: on the week card while Growing, as a Material Issue while Selling."""
	_require(UI_ROLES)
	_require_project(project, "write")
	if flt(qty) != cint(qty):
		frappe.throw(_("Deaths must be a whole number"))
	qty = cint(qty)
	posting_date = str(getdate(posting_date or today()))
	if qty <= 0:
		frappe.throw(_("Deaths must be more than 0"))
	if getdate(posting_date) > getdate(today()):
		frappe.throw(_("Deaths cannot be logged for a future date"))
	status = frappe.db.get_value("Project", project, "livestock_status")
	if status == "Growing":
		alive = batch_metrics(project)["alive"]
		if qty > alive:
			frappe.throw(_("Only {0} birds are alive in batch {1}").format(_count(alive), project))
		week_cards.log_death(project, qty, posting_date, reason)
	elif status == "Selling":
		selling.log_selling_mortality(project, qty, posting_date, reason)
	else:
		frappe.throw(_("Batch {0} is not active").format(project))
	return batch_metrics(project)


def _count(value) -> str:
	"""A bird count or quantity with thousands separators (not money)."""
	return f"{flt(value):,.0f}"


def _progress(done, total) -> int:
	"""Ticked tasks as a whole percentage, 0 to 100."""
	return min(max(round(done * 100 / total), 0), 100) if total else 0


def _template_weeks(template: str) -> int:
	stages = frappe.get_cached_doc("Livestock Template", template).stages
	return max((cint(stage.end_week) for stage in stages), default=0)


def _label(warehouse: str | None) -> str | None:
	"""A warehouse's own name, without the company suffix."""
	return warehouse and (frappe.db.get_value("Warehouse", warehouse, "warehouse_name") or warehouse)


@frappe.whitelist()
def batch_overview(project: str) -> dict:
	"""Batch metrics plus one row per template week, the due move (if any) and their rendered views."""
	_require(UI_ROLES)
	_require_project(project, "read")
	on = today()
	metrics = batch_metrics(project, on)
	weeks = [
		_readable_week(week)
		for week in week_cards.week_summaries(project, on, _template_weeks(metrics["template"]))
	]
	move = stage_change.move_preview(project, on) if metrics["status"] == "Growing" else None
	currency = frappe.get_cached_value(
		"Company", frappe.db.get_value("Project", project, "company"), "default_currency"
	)
	can_move = bool(STAGE_CHANGE_ROLES.intersection(frappe.get_roles()))

	def money(value):
		return fmt_money(value, currency=currency)

	context = {
		"count": _count,
		"m": metrics,
		"active": metrics["status"] in purchases.ACTIVE,
		"can_move": can_move,
		"status_colour": STATUS_COLOURS.get(metrics["status"], "gray"),
		"location": _label(metrics["location"]),
		"cost_per_bird": money(metrics["cost_per_bird"]),
		"cost_to_date": money(metrics["cost_to_date"]),
		"profit": money(metrics["profit"]),
		"revenue": money(metrics["revenue"]),
		"move": move and {**move, "expected": formatdate(move["expected_date"])},
		"weeks": [
			{
				**week,
				"colour": WEEK_COLOURS[week["status"]],
				"dates": f"{formatdate(week['start'], 'd MMM')} \u2013 {formatdate(week['end'], 'd MMM')}",
				"photos": [url for url in week["attachments"] if week_cards.is_image(url)],
				"files": len([url for url in week["attachments"] if not week_cards.is_image(url)]),
				"current": week["week"] == metrics["week"] and week["status"] == "Open",
				"progress": _progress(week["tasks_done"], week["tasks_total"]),
			}
			for week in weeks
		],
	}
	return {
		**metrics,
		"weeks": weeks,
		"move": move,
		"can_move": can_move,
		"active": context["active"],
		"html": frappe.render_template("frappe_livestock/templates/livestock/batch_overview.html", context),
		"move_html": move
		and frappe.render_template(
			"frappe_livestock/templates/livestock/stage_move.html",
			{"move": move, "count": _count, "expected": formatdate(move["expected_date"])},
		),
	}


@frappe.whitelist()
def housing_overview() -> dict:
	"""Every house with its slots: who occupies each, or how long it has rested."""
	_require(UI_ROLES)
	houses = {}
	for row in housing.housing_rows(_company()):
		house = houses.setdefault(
			row["house"],
			{"house": row["house"], "label": _label(row["house"]), "role": row["role"], "slots": []},
		)
		occupied = bool(row["occupied_by"])
		if occupied and not frappe.has_permission("Project", "read", row["occupied_by"]):
			# a batch the user may not read is shown as occupied, without its name or status
			row = {**row, "occupied_by": None, "batch_status": None}
		house["slots"].append(
			{
				**row,
				"occupied": occupied,
				"label": _label(row["slot"]),
				"colour": STATUS_COLOURS.get(row["batch_status"], "gray"),
				"emptied": row["last_emptied_on"] and formatdate(row["last_emptied_on"]),
			}
		)
	houses = list(houses.values())
	for house in houses:
		house["occupied"] = sum(1 for slot in house["slots"] if slot["occupied"])
	return {
		"houses": houses,
		"html": frappe.render_template(
			"frappe_livestock/templates/livestock/housing_overview.html", {"houses": houses}
		),
	}


@frappe.whitelist()
def birds_alive_card(filters=None) -> dict:
	"""Number Card: birds alive across all active batches."""
	_require(UI_ROLES)
	alive = sum(batch_metrics(b["project"])["alive"] for b in _readable_batches())
	return {"value": alive, "fieldtype": "Int"}


@frappe.whitelist()
def stage_changes_due_card(filters=None) -> dict:
	"""Number Card: batches whose stage move is due and waiting for the owner's confirm."""
	_require(UI_ROLES)
	due = [
		b for b in stage_change.due_batches(today()) if frappe.has_permission("Project", "read", b["project"])
	]
	return {"value": len(due), "fieldtype": "Int"}


def _readable_week(week: dict) -> dict:
	"""A week whose card the user can't open shows no link and no attachments."""
	if week.get("card") and not frappe.has_permission("Job Card", "read", week["card"]):
		return {**week, "card": None, "attachments": []}
	return week


def _livestock_card(card: str, ptype: str):
	_require(UI_ROLES)
	if not frappe.has_permission("Job Card", ptype, card):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	doc = frappe.get_doc("Job Card", card)
	if not doc.livestock_week:
		frappe.throw(_("{0} is not a livestock week card").format(card))
	_require_project(doc.project, ptype)
	return doc


@frappe.whitelist()
def week_checklist(card: str) -> dict:
	"""The week card's tasks as a one-screen, big-target checklist."""
	doc = _livestock_card(card, "read")
	return {
		"html": frappe.render_template(
			"frappe_livestock/templates/livestock/week_tasks.html",
			{
				"tasks": doc.livestock_week_tasks,
				"editable": doc.docstatus == 0 and frappe.has_permission("Job Card", "write", doc.name),
			},
		)
	}


@frappe.whitelist(methods=["POST"])
def set_week_task(card: str, row: str, done: int) -> int:
	"""Tick or untick one task of an open week card; returns the stored flag."""
	doc = _livestock_card(card, "write")
	if doc.docstatus != 0:
		frappe.throw(_("Week {0} is already closed").format(doc.livestock_week))
	if not any(task.name == row for task in doc.livestock_week_tasks):
		frappe.throw(_("Task {0} is not on {1}").format(row, card))
	done = 1 if cint(done) else 0
	# re-check under a row lock: the daily close may have submitted the card since it was read
	if frappe.db.get_value("Job Card", card, "docstatus", for_update=True) != 0:
		frappe.throw(_("Week {0} is already closed").format(doc.livestock_week))
	# the card itself is not re-saved, so an open form keeps a valid timestamp
	frappe.db.set_value("Livestock Week Task Row", row, "done", done, update_modified=False)
	return done
