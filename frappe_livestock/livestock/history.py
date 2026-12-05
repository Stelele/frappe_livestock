"""Where a batch lived, and which batch held each side, on any date (spec §7).

Rebuilt from the documents, not from the Project's current fields: the placement receipt's side
from the placement date, then each stage move's (Manufacture Stock Entry's) target from its posting
date, up to the batch's `livestock_ended_on`.
"""

from itertools import pairwise

import frappe
from frappe.utils import add_days, getdate


def _stays_of(projects: list[str]) -> dict[str, list[dict]]:
	"""`stays` for many batches in a fixed number of queries."""
	if not projects:
		return {}
	batches = frappe.get_all(
		"Project",
		filters={"name": ["in", projects]},
		fields=["name", "livestock_receipt", "livestock_ended_on", "livestock_template"],
	)
	templates = list({b.livestock_template for b in batches if b.livestock_template})
	stocking_items = (
		{
			template.name: template.stocking_item
			for template in frappe.get_all(
				"Livestock Template",
				filters={"name": ["in", templates]},
				fields=["name", "stocking_item"],
			)
		}
		if templates
		else {}
	)
	receipts = {b.livestock_receipt for b in batches if b.livestock_receipt}
	placements = {}
	if receipts:
		for row in frappe.db.sql(
			"""
			select r.parent, r.project, r.warehouse, r.item_code, p.posting_date
			from `tabPurchase Receipt Item` r join `tabPurchase Receipt` p on p.name = r.parent
			where p.docstatus = 1 and r.parent in %(receipts)s and r.project in %(projects)s
			order by r.parent, r.idx
			""",
			{"receipts": tuple(receipts), "projects": tuple(projects)},
			as_dict=True,
		):
			placements.setdefault((row.parent, row.project), []).append(row)
	moves = {}
	for row in frappe.db.sql(
		"""
		select se.project, se.posting_date, d.t_warehouse, d.item_code
		from `tabStock Entry` se
		join `tabStock Entry Detail` d on d.parent = se.name and d.is_finished_item = 1
		where se.docstatus = 1 and se.purpose = 'Manufacture' and se.project in %(projects)s
		order by se.posting_date, se.posting_time, se.creation
		""",
		{"projects": tuple(projects)},
		as_dict=True,
	):
		moves.setdefault(row.project, []).append(row)

	result = {}
	for batch in batches:
		rows = placements.get((batch.livestock_receipt, batch.name), [])
		stocking_item = stocking_items.get(batch.livestock_template)
		# a mixed purchase tags its feed/medicine rows with the new batch too: the stay starts at
		# the chick row, falling back to the first row for receipts without one
		placed = next((row for row in rows if row.item_code == stocking_item), None)
		placed = placed or (rows[0] if rows else None)
		if not placed:
			result[batch.name] = []
			continue
		stays = [
			{"location": placed.warehouse, "stage": placed.item_code, "from": getdate(placed.posting_date)}
		]
		for move in moves.get(batch.name, []):
			stays.append(
				{"location": move.t_warehouse, "stage": move.item_code, "from": getdate(move.posting_date)}
			)
		for stay, following in pairwise(stays):
			stay["to"] = add_days(following["from"], -1)
		stays[-1]["to"] = getdate(batch.livestock_ended_on) if batch.livestock_ended_on else None
		result[batch.name] = stays
	return result


def stays(project: str) -> list[dict]:
	"""[{location, stage, from, to}] in order; `to` is None for the stay the batch is still in."""
	return _stays_of([project]).get(project, [])


def _stay_on(stays: list[dict], as_of) -> dict | None:
	as_of = getdate(as_of)
	for stay in reversed(stays):
		if stay["from"] <= as_of:
			return stay if stay["to"] is None or as_of <= stay["to"] else None
	return None


def location_as_of(project: str, as_of: str) -> str | None:
	"""The side (or shop) the batch was in on `as_of`; None before placement or after it ended."""
	stay = _stay_on(stays(project), as_of)
	return stay["location"] if stay else None


def _status(batch, stays: list[dict], as_of) -> str | None:
	as_of = getdate(as_of)
	if batch.livestock_status == "Cancelled":
		return "Cancelled"
	if not stays or as_of < stays[0]["from"]:
		return None
	if batch.livestock_ended_on and as_of >= getdate(batch.livestock_ended_on):
		return "Completed"
	if batch.livestock_status == "Completed" and not batch.livestock_ended_on and as_of >= stays[-1]["from"]:
		# completed before end dates were recorded: from its last move on, it is done
		return "Completed"
	moves = sum(1 for stay in stays[1:] if stay["from"] <= as_of)
	stages = frappe.get_cached_doc("Livestock Template", batch.livestock_template).stages
	return "Selling" if moves >= len(stages) else "Growing"


def _stage(batch, stays: list[dict], as_of) -> str | None:
	"""The stage item being grown on `as_of` (as the desk's stage label), or "Selling"."""
	status = _status(batch, stays, as_of)
	if status in ("Selling", "Completed"):
		return "Selling"
	if status != "Growing":
		return None
	moves = sum(1 for stay in stays[1:] if stay["from"] <= getdate(as_of))
	return frappe.get_cached_doc("Livestock Template", batch.livestock_template).stages[moves].stage_item


def snapshot(project: str, as_of: str) -> dict:
	"""{status, stage, location} of the batch on `as_of`."""
	batch = frappe.db.get_value(
		"Project",
		project,
		["name", "livestock_status", "livestock_template", "livestock_ended_on"],
		as_dict=True,
	)
	batch_stays = stays(project)
	stay = _stay_on(batch_stays, as_of)
	return {
		"status": _status(batch, batch_stays, as_of),
		"stage": _stage(batch, batch_stays, as_of),
		"location": stay["location"] if stay else None,
	}


def status_as_of(project: str, as_of: str) -> str | None:
	"""Growing, Selling or Completed on `as_of`; None before placement (Cancelled stays Cancelled)."""
	return snapshot(project, as_of)["status"]


def _sides(company: str) -> list[str]:
	groups = frappe.get_all(
		"Warehouse",
		filters={"livestock_house_role": ["is", "set"], "company": company, "is_group": 1},
		pluck="name",
	)
	if not groups:
		return []
	return frappe.get_all(
		"Warehouse",
		filters={"parent_warehouse": ["in", groups], "is_group": 0, "company": company},
		pluck="name",
		order_by="name",
	)


def occupancy(company: str, as_of: str) -> dict[str, str | None]:
	"""Every side of the company's houses → the batch holding it on `as_of`, or None.

	A batch holds each stay's side for that stay; the side it leaves for the shop it holds until it
	ends (as `stage_change._confirm` and `selling.sell_out` do). On a same-day handover the arriving
	batch holds the side.
	"""
	as_of = getdate(as_of)
	held = dict.fromkeys(_sides(company))
	batches = frappe.get_all(
		"Project",
		filters={
			"company": company,
			"livestock_template": ["is", "set"],
			"livestock_status": ["!=", "Cancelled"],
			"livestock_placement_date": ["<=", as_of],
		},
		fields=["name", "livestock_status", "livestock_ended_on"],
	)
	# a Completed batch without an end date (never backfilled) can't be placed in time: skip it
	batches = [
		b
		for b in batches
		if (b.livestock_ended_on and getdate(b.livestock_ended_on) >= as_of)
		or (not b.livestock_ended_on and b.livestock_status != "Completed")
	]
	all_stays = _stays_of([b.name for b in batches])
	claims = []
	for batch in batches:
		batch_stays = all_stays.get(batch.name, [])
		for i, stay in enumerate(batch_stays):
			if stay["location"] not in held:
				continue
			to = stay["to"]
			if i + 1 < len(batch_stays) and batch_stays[i + 1]["location"] not in held:
				# left for the shop: the side stays held until the batch ends
				to = getdate(batch.livestock_ended_on) if batch.livestock_ended_on else None
			if stay["from"] <= as_of and (to is None or as_of <= to):
				claims.append((stay["from"], batch.name, stay["location"]))
	for _from, project, side in sorted(claims):
		held[side] = project
	return held
