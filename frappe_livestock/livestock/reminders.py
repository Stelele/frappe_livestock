import frappe
from frappe.utils import add_days, cint, getdate, nowdate

from frappe_livestock.livestock import stage_change

ROLE = "Manufacturing User"
DEFAULT_REMINDER_DAYS = 3


def _stored_reminder_days() -> str | None:
	"""The saved value, or None when never saved (an Int single reads as 0 either way)."""
	return frappe.db.get_value(
		"Singles",
		{"doctype": "Livestock Settings", "field": "stage_reminder_days"},
		"value",
		order_by=None,
	)


def reminder_days_setting() -> int:
	"""Days after the due date that a reminder turns 'Overdue': 3 unless saved (0 stays 0)."""
	stored = _stored_reminder_days()
	return DEFAULT_REMINDER_DAYS if stored in (None, "") else cint(stored)


def seed_reminder_days() -> None:
	if _stored_reminder_days() in (None, ""):
		frappe.db.set_single_value("Livestock Settings", "stage_reminder_days", DEFAULT_REMINDER_DAYS)


def notify_due(today: str) -> list[str]:
	"""Nudge the owners of batches whose stage change is due; returns the Notification Logs created.

	Only notifies: moving a batch stays with `stage_change.confirm`.
	"""
	reminder_days = reminder_days_setting()
	recipients = _recipients()
	created = []
	for due in stage_change.due_batches(today):
		overdue = getdate(today) >= getdate(add_days(due["expected_date"], reminder_days))
		subject = "{}{}: move to {}?".format(
			"Overdue: " if overdue else "", due["project"], due["next_role"] or "selling"
		)
		for user in recipients:
			if _already_sent(user, due["project"]):
				continue
			log = frappe.get_doc(
				{
					"doctype": "Notification Log",
					"for_user": user,
					"type": "Alert",
					"subject": subject,
					"document_type": "Project",
					"document_name": due["project"],
				}
			).insert(ignore_permissions=True)
			created.append(log.name)
	return created


def _recipients() -> list[str]:
	users = frappe.get_all(
		"Has Role", filters={"role": ROLE, "parenttype": "User"}, pluck="parent", distinct=True
	)
	if not users:
		return []
	return frappe.get_all(
		"User",
		filters={"name": ["in", users], "enabled": 1, "user_type": "System User"},
		pluck="name",
		order_by="name",
	)


def _escape_like(text: str) -> str:
	return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _already_sent(user: str, project: str) -> bool:
	return bool(
		frappe.db.exists(
			"Notification Log",
			{
				"for_user": user,
				"document_type": "Project",
				"document_name": project,
				"subject": ["like", f"%{_escape_like(project)}: move to %"],
				"creation": [">=", f"{nowdate()} 00:00:00"],
			},
		)
	)
