import frappe
from frappe.utils import add_days, cint, getdate, nowdate

from frappe_livestock.livestock import stage_change

ROLE = "Manufacturing User"


def notify_due(today: str) -> list[str]:
	"""Nudge the owners of batches whose stage change is due; returns the Notification Logs created.

	Only notifies: moving a batch stays with `stage_change.confirm`.
	"""
	reminder_days = cint(frappe.db.get_single_value("Livestock Settings", "stage_reminder_days"))
	recipients = _recipients()
	created = []
	for due in stage_change.due_batches(today):
		overdue = getdate(today) >= getdate(add_days(due["expected_date"], reminder_days))
		subject = "{}{}: move to {}?".format(
			"Overdue: " if overdue else "", due["project"], due["next_role"] or "selling"
		)
		for user in recipients:
			if _already_sent(user, subject, due["project"]):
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


def _already_sent(user: str, subject: str, project: str) -> bool:
	return bool(
		frappe.db.exists(
			"Notification Log",
			{
				"for_user": user,
				"subject": subject,
				"document_type": "Project",
				"document_name": project,
				"creation": [">=", f"{nowdate()} 00:00:00"],
			},
		)
	)
