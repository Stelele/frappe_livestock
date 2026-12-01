import frappe
from frappe.utils import today as _today

from frappe_livestock.livestock import reminders, week_cards


def daily(today: str | None = None) -> None:
	"""Close elapsed week cards, then nudge due stage changes; one step failing never blocks the other."""
	today = today or _today()
	try:
		week_cards.close_elapsed_cards(today)
	except Exception:
		frappe.log_error(title="Livestock: closing week cards failed")
	reminders.notify_due(today)
