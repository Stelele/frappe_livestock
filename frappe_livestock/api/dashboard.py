"""Read methods for the erpnext-dashboard app's livestock pages (spec §6).

Every response carries a `period` block. Snapshot figures are as of `min(to_date, today)`; period
figures count what happened inside `from_date..to_date` (spec §4). Dates are `YYYY-MM-DD` strings
and money is in company currency, rounded to 2 decimals.
"""

import re
from datetime import date

import frappe
from frappe import _
from frappe.utils import add_days, cint, date_diff, flt, getdate, today

from frappe_livestock.api.batch import _readable_week, _template_weeks
from frappe_livestock.livestock import history, stage_change, week_cards
from frappe_livestock.livestock.metrics import batch_metrics, daily_flows, period_flows
from frappe_livestock.livestock.reminders import reminder_days_setting

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NO_FLOWS = {"deaths": 0, "sold": 0, "revenue": 0, "inputs_bought": 0}


def _iso(value) -> str | None:
	return str(getdate(value)) if value else None


def _money(value) -> float:
	return round(flt(value), 2)


def _date_arg(value, label: str) -> date:
	text = str(value) if value else ""
	try:
		if not ISO_DATE.match(text):
			raise ValueError
		return date.fromisoformat(text)
	except ValueError:
		frappe.throw(_("{0} must be a date written as YYYY-MM-DD, not {1}").format(label, value or "nothing"))


def _period(from_date, to_date) -> dict:
	"""The validated range and its snapshot date: `as_of = min(to_date, today)`."""
	start, end = _date_arg(from_date, _("From date")), _date_arg(to_date, _("To date"))
	if start > end:
		frappe.throw(_("From date {0} is after to date {1}").format(start, end))
	on = getdate(today())
	as_of = min(end, on)
	return {"from_date": str(start), "to_date": str(end), "as_of": str(as_of), "is_past": as_of < on}


def _due_moves(as_of: str, is_past: bool) -> dict | None:
	"""{batch: its §6.2 `move_due`} for every batch whose move is due on `as_of`, in a fixed number of
	queries; None for a past period (spec §4.3). Compute it once per request."""
	if is_past:
		return None
	reminder_days = reminder_days_setting()
	return {
		due["project"]: {
			"to": due["next_role"] or "Selling",
			"due_on": _iso(due["expected_date"]),
			# the stage reminder's rule (`reminders.notify_due`)
			"overdue": getdate(as_of) >= getdate(add_days(due["expected_date"], reminder_days)),
		}
		for due in stage_change.due_batches(as_of, suggest_slots=False)
	}


def _move_due(project: str, as_of: str, is_past: bool, due_moves: dict | None = None):
	"""None for a past period, False when no move is due, else {to, due_on, overdue}.

	Pass `due_moves` (from `_due_moves`) when asking for many batches.
	"""
	if is_past:
		return None
	if due_moves is None:
		due_moves = _due_moves(as_of, is_past)
	return due_moves.get(project, False)


def _batch_object(project: str, period: dict, flows: dict, due_moves: dict | None = None) -> dict:
	"""One batch as §6.2 lists it. `flows` is `period_flows` over the period, keyed by batch;
	`due_moves` is `_due_moves` for the period (worked out here when not given)."""
	m = batch_metrics(project, period["as_of"])
	moved = flows.get(project) or NO_FLOWS
	return {
		"batch": m["code"],
		"template": m["template"],
		"placement_date": _iso(m["placement_date"]),
		"ended_on": _iso(m["ended_on"]),
		"as_of": {
			"status": m["status"],
			"stage": m["stage"],
			"location": m["location"],
			"age_days": cint(m["age_days"]),
			"week": cint(m["week"]),
			"alive": cint(m["alive"]),
			"deaths": cint(m["deaths"]),
			"sold": cint(m["sold"]),
			"cost_to_date": _money(m["cost_to_date"]),
			"cost_per_bird": _money(m["cost_per_bird"]),
			"revenue": _money(m["revenue"]),
			"profit": _money(m["profit"]),
			"move_due": _move_due(project, period["as_of"], period["is_past"], due_moves),
		},
		"in_period": {
			"deaths": cint(moved["deaths"]),
			"sold": cint(moved["sold"]),
			"revenue": _money(moved["revenue"]),
			"inputs_bought": _money(moved["inputs_bought"]),
		},
	}


def _batch_names(company: str, period: dict) -> list[str]:
	"""Batches of `company` on the farm at any time in the period (spec §4.4) that the user may read."""
	if not frappe.has_permission("Project", "read"):
		return []
	return frappe.get_list(
		"Project",
		filters={
			"company": company,
			"livestock_template": ["is", "set"],
			"livestock_status": ["!=", "Cancelled"],
			"livestock_placement_date": ["<=", period["to_date"]],
		},
		or_filters=[
			["livestock_ended_on", "is", "not set"],
			["livestock_ended_on", ">=", period["from_date"]],
		],
		pluck="name",
		order_by="livestock_placement_date asc, name asc",
	)


@frappe.whitelist(methods=["GET"])
def batches_in_period(company: str, from_date: str, to_date: str) -> dict:
	"""Every batch in the period, oldest placement first (spec §6.2)."""
	period = _period(from_date, to_date)
	frappe.has_permission("Company", "read", company, throw=True)
	names = _batch_names(company, period)
	flows = period_flows(names, period["from_date"], period["to_date"])
	due_moves = _due_moves(period["as_of"], period["is_past"])
	return {
		"period": period,
		"batches": [_batch_object(name, period, flows, due_moves) for name in names],
	}


def _weeks(project: str, template: str, stays: list[dict], period: dict) -> list[dict]:
	"""The batch's whole life, one row per template week, with status as of the period's end."""
	on = today()
	rows = []
	for week in week_cards.week_summaries(project, on, _template_weeks(template), as_of=period["as_of"]):
		week = _readable_week(week)
		# a week not begun by `as_of` has no stay of its own then, as its status says (Upcoming)
		stay = history._stay_on(stays, week["start"]) if week["start"] <= getdate(period["as_of"]) else None
		rows.append(
			{
				"week": week["week"],
				"start": _iso(week["start"]),
				"end": _iso(week["end"]),
				"status": week["status"],
				"stage": stay and stay["stage"],
				"location": stay and stay["location"],
				"deaths": cint(week["deaths"]),
				"tasks_done": week["tasks_done"],
				"tasks_total": cint(week["tasks_total"]),
				"photos": sum(1 for url in week["attachments"] if week_cards.is_image(url)),
				"job_card": week["card"],
			}
		)
	return rows


def _daily(project: str, placed: int, placement_date, ended_on, period: dict) -> list[dict]:
	"""One row per day of the range within the batch's life, `alive` at each day's end."""
	start = max(getdate(period["from_date"]), getdate(placement_date))
	# `ended_on` is as of the period's end, so never after `as_of`
	end = getdate(ended_on or period["as_of"])
	if start > end:
		return []
	# from placement, so the days before the range count toward `alive`
	days = daily_flows([project], placement_date, end).get(project, {})
	alive = placed
	rows = []
	for offset in range(date_diff(end, placement_date) + 1):
		on = str(add_days(placement_date, offset))
		moved = days.get(on) or NO_FLOWS
		alive -= cint(moved["deaths"]) + cint(moved["sold"])
		if getdate(on) >= start:
			rows.append(
				{
					"date": on,
					"deaths": cint(moved["deaths"]),
					"sold": cint(moved["sold"]),
					"revenue": _money(moved["revenue"]),
					"inputs_bought": _money(moved["inputs_bought"]),
					"alive": max(alive, 0),
				}
			)
	return rows


@frappe.whitelist(methods=["GET"])
def batch_detail(batch: str, from_date: str, to_date: str) -> dict:
	"""One batch: its §6.2 entry, its weeks, where it lived and its days in the range (spec §6.3)."""
	period = _period(from_date, to_date)
	frappe.has_permission("Project", "read", batch, throw=True)
	project = frappe.db.get_value(
		"Project",
		batch,
		["company", "livestock_template", "livestock_placement_date", "livestock_placed_qty"],
		as_dict=True,
	)
	if not project or not project.livestock_template:
		frappe.throw(_("{0} is not a livestock batch").format(batch))
	frappe.has_permission("Company", "read", project.company, throw=True)

	entry = _batch_object(batch, period, period_flows([batch], period["from_date"], period["to_date"]))
	stays = history.stays(batch)
	return {
		"period": period,
		"batch": entry,
		"weeks": _weeks(batch, project.livestock_template, stays, period),
		"stays": [
			{"location": s["location"], "stage": s["stage"], "from": _iso(s["from"]), "to": _iso(s["to"])}
			for s in stays
		],
		"daily": _daily(
			batch,
			cint(project.livestock_placed_qty),
			project.livestock_placement_date,
			entry["ended_on"],
			period,
		),
	}
