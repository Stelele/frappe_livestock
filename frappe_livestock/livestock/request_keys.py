"""Retry keys for the dashboard's writes (spec §13.2).

A phone on a bad connection may send the same write twice. Each write carries the caller's `key`,
stored on the document the write created. A repeat with a used key gets the first call's result
back and does nothing else; a key reused for another action, batch or payload is refused.

The result is not stored as such: each source rebuilds it from the documents the first call made,
so a repeat returns exactly the names that call returned.
"""

import frappe
from frappe import _
from frappe.utils import cint, getdate

from frappe_livestock.livestock.purchases import chain_result

MAX_KEY = 100


def _purchase_invoice(key: str) -> dict | None:
	row = frappe.db.get_value(
		"Purchase Invoice",
		{"livestock_request_key": key},
		["name", "company", "supplier", "amended_from"],
		as_dict=True,
	)
	if not row:
		return None
	result = chain_result(row.name)
	return {
		"action": "amend_livestock_purchase" if row.amended_from else "create_livestock_purchase",
		"batch": result["batch"],
		"result": result,
		"identity": {"company": row.company, "supplier": row.supplier, "amended_from": row.amended_from},
	}


def _mortality_row(key: str) -> dict | None:
	"""A death logged on a week card (the card may since have closed)."""
	row = frappe.db.get_value(
		"Livestock Mortality Log",
		{"request_key": key, "parenttype": "Job Card"},
		["parent", "qty", "date"],
		as_dict=True,
	)
	if not row:
		return None
	batch = frappe.db.get_value("Job Card", row.parent, "project")
	return {
		"action": "log_deaths",
		"batch": batch,
		"result": {"batch": batch, "name": row.parent},
		"identity": {"qty": cint(row.qty), "posting_date": str(getdate(row.date))},
	}


def _stock_entry(key: str) -> dict | None:
	"""A selling batch's deaths (Material Issue) or a stage move (Manufacture)."""
	entry = frappe.db.get_value(
		"Stock Entry",
		{"livestock_request_key": key},
		["name", "project", "purpose", "posting_date"],
		as_dict=True,
	)
	if not entry:
		return None
	if entry.purpose == "Manufacture":
		return {
			"action": "confirm_move",
			"batch": entry.project,
			"result": {"batch": entry.project, "name": entry.name},
		}
	qty = sum(frappe.get_all("Stock Entry Detail", filters={"parent": entry.name}, pluck="qty"))
	return {
		"action": "log_deaths",
		"batch": entry.project,
		"result": {"batch": entry.project, "name": entry.name},
		"identity": {"qty": cint(qty), "posting_date": str(getdate(entry.posting_date))},
	}


def clear_amended_key(doc, method=None):
	"""Stock Entry before_insert: a desk amend copies the cancelled entry's retry key, which is unique.

	The key belongs to the dashboard call that made the original; the endpoints never amend.
	"""
	if doc.get("amended_from"):
		doc.livestock_request_key = None


# each source finds the write that stored `key`, or None
SOURCES = [_purchase_invoice, _mortality_row, _stock_entry]


def validate_key(key) -> str:
	key = (key if isinstance(key, str) else "").strip()
	if not key or len(key) > MAX_KEY:
		frappe.throw(_("A request key of 1 to {0} characters is required").format(MAX_KEY))
	return key


def find_by_key(key: str) -> dict | None:
	"""{"action", "batch", "result", "identity"} of the write that stored `key`, or None."""
	for source in SOURCES:
		found = source(key)
		if found:
			return found
	return None


def check_key(key: str, action: str, batch: str | None = None, identity: dict | None = None):
	"""The first call's result when `key` was already used for this same request, else None.

	`batch` and `identity` are compared only when given: a purchase doesn't know its batch up front.
	"""
	found = find_by_key(validate_key(key))
	if not found:
		return None
	stored = found.get("identity") or {}
	if (
		found["action"] != action
		or (batch is not None and found["batch"] != batch)
		or any(stored.get(field) != value for field, value in (identity or {}).items())
	):
		frappe.throw(_("Request key {0} was already used for a different request").format(key))
	return found["result"]
