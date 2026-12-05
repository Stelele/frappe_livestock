"""Logging deaths: the one set of rules behind the desk's Log mortality and the dashboard's Log deaths."""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, today

from frappe_livestock.livestock import selling, week_cards
from frappe_livestock.livestock.metrics import batch_metrics


def log_deaths(
	project: str,
	qty,
	posting_date: str | None = None,
	reason: str | None = None,
	request_key: str | None = None,
) -> str:
	"""Record `qty` deaths on `posting_date` (today when not given); returns the document written to.

	While Growing they go on the week card holding that date (refused once its week is closed);
	while Selling they are a Material Issue from the shop. `request_key` is stored on the death row or
	the Material Issue (spec §13.2).
	"""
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
			frappe.throw(_("Only {0} birds are alive in batch {1}").format(f"{flt(alive):,.0f}", project))
		return week_cards.log_death(project, qty, posting_date, reason, request_key)
	if status == "Selling":
		return selling.log_selling_mortality(project, qty, posting_date, reason, request_key)
	frappe.throw(_("Batch {0} is not active").format(project))
