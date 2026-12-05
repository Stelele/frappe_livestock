import frappe
from frappe import _
from frappe.utils import add_days, cint, date_diff, getdate, today

from frappe_livestock.livestock.template import ensure_workstation_type


def _groups(role: str, company: str) -> list[str]:
	return frappe.get_all(
		"Warehouse",
		filters={"livestock_house_role": role, "company": company, "is_group": 1},
		pluck="name",
	)


def slots_for_role(role: str, company: str) -> list[str]:
	groups = _groups(role, company)
	if not groups:
		return []
	return frappe.get_all(
		"Warehouse",
		filters={"parent_warehouse": ["in", groups], "is_group": 0, "company": company},
		pluck="name",
		order_by="name",
	)


def free_slot(role: str, company: str, on_date: str | None = None, lock: bool = False) -> str | None:
	"""The free slot of `role` that has rested longest, or None when none is free.

	A slot is free when nothing occupies it now and, with `on_date`, no earlier flock's week log
	runs past that day. `lock` row-locks each candidate slot, so concurrent placements serialize
	on the slots.
	"""
	free = []
	for slot in slots_for_role(role, company):
		occupied_by, emptied = frappe.db.get_value(
			"Warehouse", slot, ["livestock_occupied_by", "livestock_last_emptied_on"], for_update=lock
		)
		if occupied_by or (on_date and slot_history_conflict(slot, on_date)):
			continue
		# never-used slots (no date) sort first
		free.append((str(emptied or ""), slot))
	return min(free)[1] if free else None


def pick_free_slot(role: str, company: str, on_date: str | None = None, lock: bool = False) -> str:
	slot = free_slot(role, company, on_date, lock)
	if slot:
		return slot
	if on_date:
		for candidate in slots_for_role(role, company):
			if frappe.db.get_value("Warehouse", candidate, "livestock_occupied_by"):
				continue
			if conflict := slot_history_conflict(candidate, on_date):
				frappe.throw(
					_(
						"No side of {0} is free for birds arriving {1}: {2} still holds {3}'s "
						"timeline until {4}"
					).format(
						role, getdate(on_date), candidate, conflict["project"], getdate(conflict["end"])
					),
					frappe.ValidationError,
				)
	frappe.throw(_("No free slot in house role {0}").format(role), frappe.ValidationError)


def slot_history_conflict(slot: str, from_date: str) -> dict | None:
	"""The last week-card time log an earlier flock left on `slot` past `from_date`, if any.

	The arriving batch's first log starts on its arrival day, so an earlier log ending that same
	day is a legal handover (SLOT_CAPACITY = 2); only one running into a later day blocks it. This
	reads the same Job Card Time Log rows ERPNext's overlap guard reads, so a placement accepted
	here can never fail later on that guard.
	"""
	first_conflicting_day = add_days(getdate(from_date), 1)
	cards = frappe.get_all("Job Card", filters={"workstation": slot, "docstatus": ["<", 2]}, pluck="name")
	if not cards:
		return None
	rows = frappe.get_all(
		"Job Card Time Log",
		filters={"parent": ["in", cards], "to_time": [">=", first_conflicting_day]},
		fields=["parent", "to_time"],
		order_by="to_time desc",
		limit=1,
	)
	if not rows:
		return None
	row = rows[0]
	return {
		"card": row.parent,
		"project": frappe.db.get_value("Job Card", row.parent, "project"),
		"end": row.to_time,
	}


def occupy(slot: str, project: str) -> None:
	frappe.db.set_value("Warehouse", slot, "livestock_occupied_by", project)


def release(slot: str, on_date: str) -> None:
	frappe.db.set_value(
		"Warehouse", slot, {"livestock_occupied_by": None, "livestock_last_emptied_on": on_date}
	)


# 2, not 1: on a same-day handover the leaving batch's last log runs to end of day while the
# arriving batch's first log starts that day
SLOT_CAPACITY = 2


def _ensure_workstation(slot: str) -> None:
	if frappe.db.exists("Workstation", slot):
		if cint(frappe.db.get_value("Workstation", slot, "production_capacity")) < SLOT_CAPACITY:
			frappe.db.set_value("Workstation", slot, "production_capacity", SLOT_CAPACITY)
		return
	frappe.get_doc(
		{
			"doctype": "Workstation",
			"workstation_name": slot,
			"workstation_type": ensure_workstation_type(),
			"warehouse": slot,
			"hour_rate": 0,
			"production_capacity": SLOT_CAPACITY,
		}
	).insert(ignore_permissions=True)


def ensure_slot_workstation(warehouse_doc, method=None) -> None:
	"""Warehouse.on_update: give each slot under a house-role group a Workstation.

	When the saved warehouse is itself a role group, cover its existing slots too.
	"""
	if warehouse_doc.is_group:
		if warehouse_doc.get("livestock_house_role"):
			for slot in frappe.get_all(
				"Warehouse", filters={"parent_warehouse": warehouse_doc.name, "is_group": 0}, pluck="name"
			):
				_ensure_workstation(slot)
		return
	parent = warehouse_doc.parent_warehouse
	if parent and frappe.db.get_value("Warehouse", parent, "livestock_house_role"):
		_ensure_workstation(warehouse_doc.name)


def ensure_all_slot_workstations(company: str) -> None:
	groups = frappe.get_all(
		"Warehouse",
		filters={"livestock_house_role": ["is", "set"], "company": company, "is_group": 1},
		pluck="livestock_house_role",
	)
	for role in set(groups):
		for slot in slots_for_role(role, company):
			_ensure_workstation(slot)


def housing_rows(company: str) -> list[dict]:
	rows = []
	for group in frappe.get_all(
		"Warehouse",
		filters={"livestock_house_role": ["is", "set"], "company": company, "is_group": 1},
		fields=["name", "livestock_house_role"],
		order_by="name",
	):
		for slot in frappe.get_all(
			"Warehouse",
			filters={"parent_warehouse": group.name, "is_group": 0},
			fields=["name", "livestock_occupied_by", "livestock_last_emptied_on"],
			order_by="name",
		):
			occupied_by = slot.livestock_occupied_by or None
			emptied = slot.livestock_last_emptied_on
			rows.append(
				{
					"house": group.name,
					"role": group.livestock_house_role,
					"slot": slot.name,
					"occupied_by": occupied_by,
					"batch_status": frappe.db.get_value("Project", occupied_by, "livestock_status")
					if occupied_by
					else None,
					"last_emptied_on": emptied,
					"rested_days": date_diff(today(), emptied) if emptied and not occupied_by else None,
				}
			)
	return rows
