"""Weekly Job Cards: checklist, mortality and auto-close, with no timers (spec §7.3, §7.5).

Each week of a stage is one Work Order operation (in week order) and so one Job Card. A card
carries only its own week's deaths: ERPNext adds per-operation losses up (`get_upstream_process_loss`),
so the stage's process loss is the sum of the weeks' deaths. ERPNext gives every card the Work Order
qty as `for_quantity`; closing a card hands its survivors on as the next week's `for_quantity`.
"""

import re
from datetime import datetime, timedelta

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, getdate, now_datetime

WEEK_SUFFIX = re.compile(r" W(\d+)$")


def _livestock_template(project: str | None) -> str | None:
	if project:
		return frappe.db.get_value("Project", project, "livestock_template")


def week_bounds(project: str, week: int) -> tuple[datetime, datetime]:
	placement = get_datetime(getdate(frappe.db.get_value("Project", project, "livestock_placement_date")))
	start = placement + timedelta(days=(cint(week) - 1) * 7)
	return start, start + timedelta(days=7, seconds=-1)


def populate_card(doc, method=None):
	"""Job Card before_insert: set the week and copy that week's template tasks."""
	project = doc.project or frappe.db.get_value("Work Order", doc.work_order, "project")
	template = _livestock_template(project)
	match = WEEK_SUFFIX.search(doc.operation or "")
	if not (template and match):
		return
	doc.livestock_week = cint(match.group(1))
	tasks = frappe.get_all(
		"Livestock Template Week Task",
		filters={"parent": template, "parenttype": "Livestock Template", "week": doc.livestock_week},
		pluck="task",
		order_by="idx",
	)
	doc.set("livestock_week_tasks", [{"task": task, "done": 0} for task in tasks])


def deaths_in_card(card) -> int:
	return sum(cint(row.qty) for row in card.get("livestock_mortality") or [])


def validate_mortality(doc, method=None):
	"""Job Card validate: every death row counts at least one bird, and no more die than are alive."""
	for row in doc.get("livestock_mortality") or []:
		if cint(row.qty) <= 0:
			frappe.throw(_("Row {0}: mortality qty must be greater than 0").format(row.idx))
	deaths = deaths_in_card(doc)
	alive = cint(doc.for_quantity)
	if deaths > alive:
		frappe.throw(_("Mortality ({0}) exceeds birds alive ({1})").format(deaths, alive))


def _birds_in(card) -> float:
	"""What the previous week completed, or the card's own qty for a stage's first week."""
	previous = frappe.get_all(
		"Work Order Operation",
		filters={"parent": card.work_order, "sequence_id": ["<", card.sequence_id]},
		fields=["sequence_id", "completed_qty"],
		order_by="sequence_id desc",
	)
	if not (card.sequence_id and previous):
		return card.for_quantity
	last = previous[0].sequence_id
	# an earlier week still open has no completed qty yet: count it as nothing completed
	return min(flt(row.completed_qty) for row in previous if row.sequence_id == last)


def fill_week_log(card, on: datetime | None = None) -> None:
	"""Give the card its one time log spanning the week, cut at `on` when it closes early."""
	start, end = week_bounds(card.project, card.livestock_week)
	if on:
		# a batch moved before this week began gets a zero-length log at the move: none outlives it
		end = min(end, get_datetime(on))
		start = min(start, end)
	card.for_quantity = _birds_in(card)
	deaths = deaths_in_card(card)
	card.append(
		"time_logs",
		{
			"from_time": start,
			"to_time": end,
			"completed_qty": card.for_quantity - deaths,
			"process_loss_qty": deaths,
		},
	)
	card.process_loss_qty = deaths


def close_card(card_name: str, on: datetime | None = None) -> None:
	"""Write one time log spanning the week (cut at `on` when closing early) and submit the card."""
	card = frappe.get_doc("Job Card", card_name)
	if card.docstatus != 0:
		return
	# one log per week: an amended card arrives with its cancelled original's logs, so replace them
	card.set("time_logs", [])
	fill_week_log(card, on)
	card.flags.ignore_permissions = True
	card.submit()


def fill_log_on_submit(doc, method=None):
	"""Job Card before_validate (on submit): an owner submitting a livestock week card by hand gets its log.

	ERPNext computes the card's totals in `validate` and wants a time log on submit, so the log is
	written here, up to now (or the week's end, if that came first).
	"""
	if doc._action == "submit" and cint(doc.get("livestock_week")) and not doc.get("time_logs"):
		fill_week_log(doc, now_datetime())


def hand_on_survivors(doc, method=None):
	"""Job Card on_submit: a closed livestock week passes its survivors to the next week."""
	if cint(doc.get("livestock_week")):
		_hand_on_survivors(doc)


def _hand_on_survivors(card) -> None:
	"""The next week's open cards start with the birds this week ended with."""
	following = frappe.get_all(
		"Job Card",
		filters={"work_order": card.work_order, "docstatus": 0, "sequence_id": [">", card.sequence_id]},
		fields=["name", "sequence_id"],
		order_by="sequence_id",
	)
	for row in following:
		if row.sequence_id != following[0].sequence_id:
			break
		frappe.db.set_value("Job Card", row.name, "for_quantity", card.total_completed_qty)


def close_elapsed_cards(today: str, project: str | None = None) -> list[str]:
	"""Close every open week card whose week ended before `today`, earliest week first.

	Only `project`'s cards when given.

	Returns only the cards actually closed; failures are in the Error Log.
	"""
	cutoff = get_datetime(getdate(today))
	closed = []
	filters = {"docstatus": 0, "livestock_week": [">", 0], "project": ["is", "set"]}
	if project:
		filters["project"] = project
	for row in frappe.get_all(
		"Job Card",
		filters=filters,
		fields=["name", "project", "livestock_week", "work_order", "sequence_id"],
		order_by="project, sequence_id",
	):
		try:
			if week_bounds(row.project, row.livestock_week)[1] >= cutoff or _awaits_move(row):
				continue
		except Exception:
			# e.g. a batch Project without a placement date: skip it, keep closing the others
			frappe.log_error(title=f"Livestock: could not check week card {row.name}")
			continue
		if _try_close(row.name):
			closed.append(row.name)
	return closed


def _awaits_move(card) -> bool:
	"""A stage's last week card stays open until the owner confirms the move (stage_change closes it).

	Deaths while a move is overdue still land on it, and so in the stage's loss.
	"""
	last = frappe.db.get_value(
		"Job Card",
		{"work_order": card.work_order, "docstatus": ["<", 2]},
		"sequence_id",
		order_by="sequence_id desc",
	)
	if cint(card.sequence_id) != cint(last):
		return False
	return frappe.db.get_value("Work Order", card.work_order, "production_item") == _current_stage_item(
		card.project
	)


def _current_stage_item(project: str) -> str | None:
	"""The stage item a Growing batch is producing now, or None once it is no longer growing."""
	status, template, idx = frappe.db.get_value(
		"Project", project, ["livestock_status", "livestock_template", "livestock_stage_idx"]
	)
	stages = frappe.get_cached_doc("Livestock Template", template).stages if template else []
	if status == "Growing" and cint(idx) < len(stages):
		return stages[cint(idx)].stage_item


def _current_stage_start(project: str):
	"""The date the batch entered its current stage: its last stage move, else its placement."""
	stage_orders = frappe.get_all("Work Order", filters={"project": project}, pluck="name")
	moved = stage_orders and frappe.db.get_value(
		"Stock Entry",
		{"work_order": ["in", stage_orders], "purpose": "Manufacture", "docstatus": 1},
		"posting_date",
		order_by="posting_date desc",
	)
	return getdate(moved or frappe.db.get_value("Project", project, "livestock_placement_date"))


def _earliest_open_card(project: str):
	"""The current stage's first open week card (the overdue last week, or a new stage's first)."""
	stage_item = _current_stage_item(project)
	if not stage_item:
		return None
	work_order = frappe.db.get_value(
		"Work Order", {"project": project, "production_item": stage_item, "docstatus": 1}
	)
	names = frappe.get_all(
		"Job Card",
		filters={"work_order": work_order, "docstatus": 0, "livestock_week": [">", 0]},
		pluck="name",
		order_by="livestock_week asc, sequence_id asc",
		limit=1,
	)
	return frappe.get_doc("Job Card", names[0]) if names else None


def _try_close(card_name: str) -> bool:
	"""Close one card; a card that cannot submit is logged and rolled back so the others still close."""
	save_point = "livestock_close_card"
	frappe.db.savepoint(save_point)
	try:
		close_card(card_name)
	except Exception:
		frappe.db.rollback(save_point=save_point)
		frappe.log_error(title=f"Livestock: could not close week card {card_name}")
		return False
	frappe.db.release_savepoint(save_point)
	return True


IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp")


def _week_card(project: str, week: int):
	"""The batch's live (draft or submitted) card for `week`, newest first if one was amended."""
	name = frappe.db.get_value(
		"Job Card",
		{"project": project, "livestock_week": week, "docstatus": ["<", 2]},
		"name",
		order_by="creation desc",
	)
	return frappe.get_doc("Job Card", name) if name else None


def log_death(
	project: str, qty: int, posting_date: str, reason: str | None = None, request_key: str | None = None
) -> str:
	"""Append a death row to the open card of the week holding `posting_date`; returns the card.

	`request_key` is the dashboard's retry key, stored on the row (spec §13.2).

	Elapsed weeks are closed first: ERPNext refuses to save week N+1's card while week N is open.
	"""
	close_elapsed_cards(frappe.utils.today(), project)
	placement = frappe.db.get_value("Project", project, "livestock_placement_date")
	if not placement:
		frappe.throw(_("Batch {0} has no placement date").format(project))
	placement = getdate(placement)
	week = (getdate(posting_date) - placement).days // 7 + 1
	card = _week_card(project, week) if week > 0 else None
	if not (card and card.docstatus == 0):
		# no open card for that week: a move is overdue (the stage's last card is still open) or came
		# early (the new stage's first card is open): either holds deaths since the stage began
		fallback = _earliest_open_card(project)
		if (
			fallback
			and getdate(posting_date) >= _current_stage_start(project)
			# a week this stage already closed keeps its deaths closed: no back-filling into later weeks
			and not frappe.db.exists(
				"Job Card", {"work_order": fallback.work_order, "livestock_week": week, "docstatus": 1}
			)
		):
			card = fallback
	if not card:
		frappe.throw(_("Batch {0} has no week card for {1}").format(project, posting_date))
	if card.docstatus != 0:
		frappe.throw(_("Week {0} is already closed").format(week), frappe.ValidationError)
	card.append(
		"livestock_mortality",
		{"date": posting_date, "qty": cint(qty), "reason": reason, "request_key": request_key},
	)
	card.flags.ignore_permissions = True
	card.save()
	return card.name


def _attachments(card_name: str) -> list[str]:
	return frappe.get_all(
		"File",
		filters={"attached_to_doctype": "Job Card", "attached_to_name": card_name, "is_folder": 0},
		pluck="file_url",
		order_by="creation",
	)


def is_image(file_url: str) -> bool:
	return (file_url or "").lower().endswith(IMAGE_EXTENSIONS)


def _stage_ends(project: str) -> tuple[dict, dict]:
	"""({work order: date of the move that ended its stage}, {work order: its last card's sequence})."""
	moves = {
		row.work_order: getdate(row.posting_date)
		for row in frappe.get_all(
			"Stock Entry",
			filters={"project": project, "purpose": "Manufacture", "docstatus": 1},
			fields=["work_order", "posting_date"],
		)
	}
	last = {}
	for row in frappe.get_all(
		"Job Card",
		filters={"project": project, "docstatus": ["<", 2]},
		fields=["work_order", "sequence_id"],
	):
		last[row.work_order] = max(last.get(row.work_order, 0), cint(row.sequence_id))
	return moves, last


def _closed_on(card, end, moves: dict, last: dict):
	"""When a closed card's week closed: its last day, or the move that ended its stage if earlier.

	A stage's last week stays open until its move (`_awaits_move`), so it closes on the move.
	"""
	moved = moves.get(card.work_order)
	if not moved:
		return end.date()
	if cint(card.sequence_id) == last.get(card.work_order):
		return moved
	return min(end.date(), moved)


def week_summaries(project: str, today: str, weeks: int, as_of: str | None = None) -> list[dict]:
	"""One row per template week: its card, status, ticked tasks, deaths and attachments.

	With `as_of`, status is as of that date (a week closed after it reads Open), and `tasks_done` is
	None when `as_of` is before `today`: ticks carry no date.
	"""
	on = getdate(as_of or today)
	past = bool(as_of) and getdate(as_of) < getdate(today)
	# the stage ends only matter before today: on the day itself a submitted card is closed as of now
	moves, last = _stage_ends(project) if past else ({}, {})
	rows = []
	for week in range(1, weeks + 1):
		card = _week_card(project, week)
		start, end = week_bounds(project, week)
		if as_of and start > get_datetime(on):
			status = "Upcoming"
		elif card and card.docstatus == 1 and (not past or _closed_on(card, end, moves, last) <= on):
			status = "Closed"
		elif card and start <= get_datetime(on):
			status = "Open"
		else:
			status = "Upcoming"
		tasks = card.get("livestock_week_tasks") if card else []
		if card and as_of:
			deaths = sum(
				cint(row.qty) for row in card.get("livestock_mortality") or [] if getdate(row.date) <= on
			)
		else:
			deaths = deaths_in_card(card) if card else 0
		rows.append(
			{
				"week": week,
				"start": start.date(),
				"end": end.date(),
				"card": card.name if card else None,
				"status": status,
				"tasks_done": None if past else sum(1 for t in tasks if t.done),
				"tasks_total": len(tasks),
				"deaths": deaths,
				"attachments": _attachments(card.name) if card else [],
			}
		)
	return rows
