"""Methods for the erpnext-dashboard app's livestock pages: reads (spec §6) and the death and move
writes (spec §13).

Every response carries a `period` block. Snapshot figures are as of `min(to_date, today)`; period
figures count what happened inside `from_date..to_date` (spec §4). Dates are `YYYY-MM-DD` strings
and money is in company currency, rounded to 2 decimals.
"""

import math
import re
from bisect import bisect_right
from datetime import date, timedelta

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, date_diff, flt, getdate, today

from frappe_livestock.api.batch import (
	STAGE_CHANGE_ROLES,
	UI_ROLES,
	_readable_week,
	_require,
	_require_project,
	_template_weeks,
)
from frappe_livestock.livestock import history, mortality, prices, stage_change, week_cards
from frappe_livestock.livestock.dashboard_role import has_dashboard_role
from frappe_livestock.livestock.metrics import batch_metrics, cost_as_of, daily_flows, period_flows
from frappe_livestock.livestock.reminders import reminder_days_setting
from frappe_livestock.livestock.request_keys import check_key, validate_key

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NO_FLOWS = {"deaths": 0, "sold": 0, "revenue": 0, "inputs_bought": 0}
GROUPINGS = ("day", "week", "month", "quarter")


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
			"overdue": _overdue(due["expected_date"], as_of, reminder_days),
		}
		for due in stage_change.due_batches(as_of, suggest_slots=False)
	}


def _overdue(expected_date, on, reminder_days: int) -> bool:
	"""The stage reminder's rule (`reminders.notify_due`)."""
	return getdate(on) >= getdate(add_days(expected_date, reminder_days))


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


def _batch_rows(company: str, period: dict, fields: list[str] | None = None) -> list:
	"""Batches of `company` on the farm at any time in the period (spec §4.4) that the user may read,
	oldest placement first."""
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
		fields=fields or ["name"],
		order_by="livestock_placement_date asc, name asc",
	)


def _batch_names(company: str, period: dict) -> list[str]:
	"""Names of `_batch_rows`."""
	return [row.name for row in _batch_rows(company, period)]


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


def _bucket_start(day: date, grouping: str) -> date:
	"""The first date of the chart bucket holding `day`: weeks start on Sunday."""
	if grouping == "week":
		return day - timedelta(days=(day.weekday() + 1) % 7)
	if grouping == "month":
		return day.replace(day=1)
	if grouping == "quarter":
		return day.replace(month=(day.month - 1) // 3 * 3 + 1, day=1)
	return day


def _buckets(period: dict, grouping: str) -> list[tuple[date, date]]:
	"""(first date, last date) of every bucket from the range's start to `as_of`.

	The first may start before the range. Buckets after `as_of` (today, for a range that runs on)
	are left out: they have nothing to show yet, and `alive` would only repeat today's count.
	"""
	start, end = _bucket_start(getdate(period["from_date"]), grouping), getdate(period["as_of"])
	buckets = []
	while start <= end:
		if grouping == "day":
			following = start + timedelta(days=1)
		elif grouping == "week":
			following = start + timedelta(days=7)
		else:
			following = getdate(add_months(start, 1 if grouping == "month" else 3))
		buckets.append((start, following - timedelta(days=1)))
		start = following
	return buckets


def _in_period(row, period: dict) -> bool:
	"""Spec §4.4 for a row of `_batch_rows`."""
	return str(row.livestock_placement_date) <= period["to_date"] and (
		not row.livestock_ended_on or str(row.livestock_ended_on) >= period["from_date"]
	)


class _Farm:
	"""The company's batches over a window of dates, loaded in a fixed number of queries, so farm-wide
	snapshots on any day of the window are worked out in memory.

	A batch counts on a day when its status then is Growing or Selling: the Project's own status from
	today on (as the desk shows it), rebuilt from its stays before. Its birds alive are placed minus
	deaths and birds sold up to that day.
	"""

	def __init__(self, rows: list, to_date: str):
		self.rows = rows
		self.today = getdate(today())
		names = [row.name for row in rows]
		self.stays = history._stays_of(names)
		start = min((row.livestock_placement_date for row in rows), default=to_date)
		self.days = daily_flows(names, start, to_date)
		self.losses = {}
		for project, days in self.days.items():
			dates, running, totals = sorted(days), 0, []
			for on in dates:
				running += cint(days[on]["deaths"]) + cint(days[on]["sold"])
				totals.append(running)
			self.losses[project] = (dates, totals)

	def _status(self, row, day: date) -> str | None:
		if getdate(row.livestock_placement_date) > day:
			return None
		if day >= self.today:
			return row.livestock_status
		return history._status(row, self.stays.get(row.name, []), day)

	def active(self, day) -> list:
		day = getdate(day)
		return [row for row in self.rows if self._status(row, day) in ("Growing", "Selling")]

	def alive(self, day) -> int:
		day = getdate(day)
		alive = 0
		for row in self.active(day):
			dates, totals = self.losses.get(row.name, ([], []))
			at = bisect_right(dates, str(day))
			alive += max(cint(row.livestock_placed_qty) - (totals[at - 1] if at else 0), 0)
		return alive


def _range_cards(company: str, farm: _Farm, period: dict) -> tuple[dict, dict]:
	"""The §6.1 card values for one range (§4.3 figures and `profit_completed` left out), and the
	side occupancy as of its end."""
	rows = [row for row in farm.rows if _in_period(row, period)]
	flows = period_flows([row.name for row in rows], period["from_date"], period["to_date"])

	def total(key):
		return sum(flt(f[key]) for f in flows.values())

	placed = sum(
		cint(row.livestock_placed_qty)
		for row in rows
		if period["from_date"] <= str(row.livestock_placement_date) <= period["to_date"]
	)
	deaths = cint(total("deaths"))
	base = farm.alive(add_days(period["from_date"], -1)) + placed
	occupied = history.occupancy(company, period["as_of"])
	cards = {
		"placed": placed,
		"deaths": deaths,
		"mortality_pct": round(deaths * 100 / base, 1) if base else 0.0,
		"sold": cint(total("sold")),
		"revenue": _money(total("revenue")),
		"inputs_bought": _money(total("inputs_bought")),
		"alive": farm.alive(period["as_of"]),
		"active_batches": len(farm.active(period["as_of"])),
		"sides_occupied": sum(1 for batch in occupied.values() if batch),
	}
	return cards, occupied


def _profit_completed(farm: _Farm, period: dict) -> float:
	"""Whole-life profit of the batches that ended in the period (spec §6.1)."""
	ended = [
		row
		for row in farm.rows
		if row.livestock_ended_on and period["from_date"] <= str(row.livestock_ended_on) <= period["to_date"]
	]
	if not ended:
		return 0.0
	names = [row.name for row in ended]
	start = min(row.livestock_placement_date for row in ended)
	# no cut-off: every document of the batch, as `batch_metrics` takes a finished batch's profit
	revenue = sum(f["revenue"] for f in period_flows(names, start, "9999-12-31").values())
	return _money(revenue - sum(cost_as_of(names, None).values()))


def _charts(farm: _Farm, period: dict, grouping: str) -> dict:
	"""Zero-filled series per bucket up to `as_of`; `alive` at each bucket's end (never past `as_of`)."""
	buckets = _buckets(period, grouping)
	totals = {
		start: {"deaths": 0, "sold": 0, "revenue": 0.0, "inputs_bought": 0.0} for start, _end in buckets
	}
	names = {row.name for row in farm.rows if _in_period(row, period)}
	for project, days in farm.days.items():
		if project not in names:
			continue
		for on, moved in days.items():
			# up to `as_of`, as the buckets are: a flow dated after today has no bucket yet
			if period["from_date"] <= on <= period["as_of"]:
				bucket = totals[_bucket_start(getdate(on), grouping)]
				for key in bucket:
					bucket[key] += moved[key]
	as_of = getdate(period["as_of"])
	return {
		"deaths": [{"period": str(start), "value": cint(totals[start]["deaths"])} for start, _end in buckets],
		"sold": [
			{
				"period": str(start),
				"qty": cint(totals[start]["sold"]),
				"revenue": _money(totals[start]["revenue"]),
			}
			for start, _end in buckets
		],
		"inputs": [
			{"period": str(start), "amount": _money(totals[start]["inputs_bought"])}
			for start, _end in buckets
		],
		"alive": [{"period": str(start), "value": farm.alive(min(end, as_of))} for start, end in buckets],
	}


def _housing(company: str, occupied: dict, period: dict) -> list[dict]:
	"""Each house (in the desk's order) with its sides, the batch holding each as of the period's end,
	and the days an empty side has rested (None for a past period, spec §4.3).

	A batch the user may not read shows as occupied, without its code (spec §9, as the desk does)."""
	houses = frappe.get_all(
		"Warehouse",
		filters={"livestock_house_role": ["is", "set"], "company": company, "is_group": 1},
		fields=["name", "livestock_house_role"],
		order_by="name",
	)
	sides = {}
	if houses:
		for side in frappe.get_all(
			"Warehouse",
			filters={"parent_warehouse": ["in", [h.name for h in houses]], "is_group": 0, "company": company},
			fields=["name", "parent_warehouse", "livestock_last_emptied_on"],
			order_by="name",
		):
			sides.setdefault(side.parent_warehouse, []).append(side)
	occupants = list({batch for batch in occupied.values() if batch})
	readable = (
		set(frappe.get_list("Project", filters={"name": ["in", occupants]}, pluck="name"))
		if occupants and frappe.has_permission("Project", "read")
		else set()
	)
	on = today()

	def side_row(side):
		batch = occupied.get(side.name)
		emptied = side.livestock_last_emptied_on
		rested = date_diff(on, emptied) if emptied and not batch and not period["is_past"] else None
		return {
			"side": side.name,
			"batch": batch if batch in readable else None,
			"occupied": bool(batch),
			"resting_days": rested,
		}

	return [
		{
			"house": house.name,
			"role": house.livestock_house_role,
			"sides": [side_row(side) for side in sides.get(house.name, [])],
		}
		for house in houses
	]


@frappe.whitelist(methods=["GET"])
def farm_overview(
	company: str,
	from_date: str,
	to_date: str,
	prev_from_date: str | None = None,
	prev_to_date: str | None = None,
	grouping: str = "day",
) -> dict:
	"""The farm page: cards (with the previous range's figures), charts and housing (spec §6.1).

	A fixed number of queries, however many batches, days or buckets.
	"""
	period = _period(from_date, to_date)
	prev = _period(prev_from_date, prev_to_date) if prev_from_date or prev_to_date else None
	if grouping not in GROUPINGS:
		frappe.throw(_("Grouping must be one of {0}, not {1}").format(", ".join(GROUPINGS), grouping))
	frappe.has_permission("Company", "read", company, throw=True)

	ranges = [period, prev] if prev else [period]
	# from the day before the earliest start: the birds alive then are mortality's base
	window = {
		"from_date": str(add_days(min(r["from_date"] for r in ranges), -1)),
		"to_date": max(r["to_date"] for r in ranges),
	}
	rows = _batch_rows(
		company,
		window,
		[
			"name",
			"livestock_status",
			"livestock_template",
			"livestock_placement_date",
			"livestock_placed_qty",
			"livestock_ended_on",
		],
	)
	farm = _Farm(rows, window["to_date"])

	values, occupied = _range_cards(company, farm, period)
	values["profit_completed"] = _profit_completed(farm, period)
	due_moves = _due_moves(period["as_of"], period["is_past"])
	values["moves_due"] = (
		None
		if due_moves is None
		else sum(1 for row in rows if _in_period(row, period) and row.name in due_moves)
	)
	before = _range_cards(company, farm, prev)[0] if prev else {}

	cards = {key: {"value": value, "prev": before.get(key)} for key, value in values.items()}
	cards["sides_occupied"]["total"] = len(occupied)
	return {
		"period": period,
		"cards": {
			key: cards[key]
			for key in (
				"placed",
				"deaths",
				"mortality_pct",
				"sold",
				"revenue",
				"inputs_bought",
				"profit_completed",
				"alive",
				"active_batches",
				"sides_occupied",
				"moves_due",
			)
		},
		"charts": _charts(farm, period, grouping),
		"housing": _housing(company, occupied, period),
	}


def _today_object(batch: str) -> dict:
	"""The batch's §6.2 object for a period of today..today, as the writes return it."""
	on = today()
	period = _period(on, on)
	return _batch_object(batch, period, period_flows([batch], on, on))


def _require_dashboard(roles: set[str]) -> None:
	"""The dashboard pages' role gate: the dashboard role may call every dashboard method.

	The desk methods in api.batch keep their own checks untouched; only the dashboard
	methods below accept the dashboard role, and every method still enforces its own
	Project/Company checks.
	"""
	if not has_dashboard_role():
		_require(roles)


@frappe.whitelist(methods=["POST"])
def log_deaths(batch: str, qty, key: str, posting_date: str | None = None, reason: str | None = None) -> dict:
	"""Record deaths as the desk's Log mortality does (spec §13.1); returns the batch as of today.

	A repeat with a used `key` returns the batch and records nothing (spec §13.2).
	"""
	_require_dashboard(UI_ROLES)
	_require_project(batch, "write")
	key = validate_key(key)
	# a malformed date is refused before the key is looked up, so it can't match a stored date
	posting_date = str(_date_arg(posting_date, _("Posting date"))) if posting_date else today()
	if check_key(key, "log_deaths", batch, {"qty": flt(qty), "posting_date": posting_date}) is None:
		mortality.log_deaths(batch, qty, posting_date, reason or None, key)
	return _today_object(batch)


def _move_preview(batch: str, on: str) -> dict | None:
	preview = stage_change.move_preview(batch, on)
	if not preview:
		return None
	return {
		"from_stage": preview["from_item"],
		"to_stage": preview["to_item"],
		"next_role": preview["next_role"],
		"due_on": _iso(preview["expected_date"]),
		"overdue": _overdue(preview["expected_date"], on, reminder_days_setting()),
		"alive": cint(preview["alive"]),
		"stage_deaths": cint(preview["stage_deaths"]),
		"inputs": [
			{
				"item_code": row["item_code"],
				"item_name": frappe.get_cached_value("Item", row["item_code"], "item_name"),
				"qty": flt(row["qty"]),
				"uom": row["uom"],
			}
			for row in preview["inputs"]
		],
		"free_sides": preview["free_slots"],
		"suggested_side": preview["suggested_slot"],
	}


@frappe.whitelist(methods=["GET"])
def move_preview(batch: str) -> dict | None:
	"""What confirming the batch's due move would book (spec §13.1), or None when no move is due."""
	_require_dashboard(STAGE_CHANGE_ROLES)
	_require_project(batch, "write")
	return _move_preview(batch, today())


@frappe.whitelist(methods=["POST"])
def confirm_move(batch: str, posting_date: str, key: str, side: str | None = None) -> dict:
	"""Book the batch's due move as the desk's Confirm move does (spec §13.1); returns the batch as
	of today. A repeat with a used `key` returns the batch and books nothing (spec §13.2)."""
	_require_dashboard(STAGE_CHANGE_ROLES)
	_require_project(batch, "write")
	key = validate_key(key)
	# a malformed date is refused before the key is looked up, so it can't match a stored date
	posting_date = str(_date_arg(posting_date, _("Posting date")))
	if check_key(key, "confirm_move", batch) is None:
		preview = _move_preview(batch, today())
		if not preview:
			frappe.throw(_("No move is due for batch {0}").format(batch))
		if preview["next_role"]:
			if not side:
				frappe.throw(_("Choose a side of {0} for batch {1}").format(preview["next_role"], batch))
			if side not in preview["free_sides"]:
				frappe.throw(_("{0} is not a free side of {1}").format(side, preview["next_role"]))
		elif side:
			frappe.throw(_("The move to selling takes no side"))
		# the domain refuses a future posting date with the desk's message
		stage_change.confirm(batch, posting_date, side, key)
	return _today_object(batch)


# Who may see and set the birds' selling price; the dashboard role may too.
PRICE_ROLES = {"Sales Manager", "Sales Master Manager", "System Manager"}


def _company_birds(company: str) -> list[dict]:
	"""Each of the company's templates and its final stage's item: what the till sells."""
	if not company or not frappe.db.exists("Company", company):
		frappe.throw(_("Company {0} does not exist").format(company or ""))
	frappe.has_permission("Company", "read", company, throw=True)
	birds = []
	for name in frappe.get_all("Livestock Template", pluck="name", order_by="name"):
		tpl = frappe.get_cached_doc("Livestock Template", name)
		if not tpl.stages or frappe.db.get_value("Warehouse", tpl.selling_warehouse, "company") != company:
			continue
		item_code = tpl.stages[-1].stage_item
		birds.append(
			{
				"template": tpl.name,
				"item_code": item_code,
				"item_name": frappe.get_cached_value("Item", item_code, "item_name"),
			}
		)
	return birds


def _bird_row(bird: dict, price_list: str) -> dict:
	return {**bird, "rate": prices.get_rate(bird["item_code"], price_list)}


@frappe.whitelist(methods=["GET"])
def bird_prices(company: str) -> dict:
	"""The selling price of each bird the company sells, on the selling price list the till reads.

	`rate` is null for a bird with no price yet.
	"""
	_require_dashboard(PRICE_ROLES)
	price_list = prices.selling_price_list()
	return {
		"price_list": price_list,
		"currency": frappe.db.get_value("Price List", price_list, "currency"),
		"birds": [_bird_row(bird, price_list) for bird in _company_birds(company)],
	}


@frappe.whitelist(methods=["POST"])
def set_bird_price(company: str, item_code: str, rate) -> dict:
	"""Set a bird's selling price (more than 0); returns its `bird_prices` row.

	Setting the same price twice changes nothing, so a retry needs no key.
	"""
	_require_dashboard(PRICE_ROLES)
	bird = next((b for b in _company_birds(company) if b["item_code"] == item_code), None)
	if not bird:
		frappe.throw(_("{0} is not a bird {1} sells").format(item_code, company))
	number = None
	if not isinstance(rate, bool):
		try:
			number = float(rate)
		except (TypeError, ValueError):  # fmt: skip
			pass
	if number is None or not math.isfinite(number) or number <= 0:
		frappe.throw(_("The price for {0} must be a number more than 0").format(bird["item_name"]))
	price_list = prices.selling_price_list()
	prices.set_rate(item_code, price_list, number)
	return _bird_row(bird, price_list)
