import frappe
from frappe.utils import today as _today

from frappe_livestock.livestock import reminders, selling, week_cards


def daily(today: str | None = None) -> None:
	"""Close elapsed week cards, nudge due stage changes and retry sell-outs; no step blocks another."""
	today = today or _today()
	try:
		week_cards.close_elapsed_cards(today)
	except Exception:
		frappe.log_error(title="Livestock: closing week cards failed")
	try:
		reminders.notify_due(today)
	except Exception:
		frappe.log_error(title="Livestock: stage change reminders failed")
	try:
		retry_sell_outs(today)
	except Exception:
		frappe.log_error(title="Livestock: sell-out retries failed")


def retry_sell_outs(today: str) -> None:
	"""A Selling batch with no birds left whose sell-out failed or never ran is completed now."""
	for project in frappe.get_all("Project", filters={"livestock_status": "Selling"}, pluck="name"):
		try:
			selling.retry_sell_out(project, today)
		except Exception:
			frappe.log_error(title=f"Livestock: sell-out retry failed for {project}")
