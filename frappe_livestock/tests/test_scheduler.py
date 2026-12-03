from unittest.mock import patch

import frappe
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.livestock import reminders
from frappe_livestock.livestock.scheduler import daily
from frappe_livestock.tests.factories import make_broiler_setup, receive_chicks

CODE = "T-BRL-2026-12-01"


class TestScheduler(ERPNextTestSuite):
	def setUp(self):
		self.setup = make_broiler_setup()
		for slot in self.setup["brooder_slots"] + self.setup["grow_slots"]:
			frappe.db.set_value(
				"Warehouse", slot, {"livestock_occupied_by": None, "livestock_last_emptied_on": "2026-11-01"}
			)
		frappe.db.set_value(
			"Project", {"livestock_status": ["in", ["Growing", "Selling"]]}, "livestock_status", "Completed"
		)
		frappe.db.set_single_value("Livestock Settings", "stage_reminder_days", 3)
		frappe.db.delete("Notification Log", {"document_type": "Project", "document_name": CODE})

	def _logs(self):
		return frappe.get_all(
			"Notification Log",
			filters={"document_type": "Project", "document_name": CODE},
			fields=["for_user", "subject"],
		)

	def _daily(self, today):
		with freeze_time(f"{today} 12:00:00"):
			daily(today)

	def test_daily_closes_cards_and_notifies_once(self):
		receive_chicks(500, "2026-12-01")
		users = reminders._recipients()
		self.assertTrue(users)
		self._daily("2026-12-28")
		self._daily("2026-12-28")
		self.assertEqual(len(self._logs()), len(users))
		for week in (1, 2, 3):
			status = frappe.db.get_value("Job Card", {"project": CODE, "livestock_week": week}, "docstatus")
			self.assertEqual(status, 1)

	def test_overdue_prefix(self):
		receive_chicks(500, "2026-12-01")
		self._daily("2026-12-28")
		self.assertTrue(all(not r.subject.startswith("Overdue: ") for r in self._logs()))
		self.assertTrue(all(r.subject.startswith(CODE) for r in self._logs()))
		frappe.db.delete("Notification Log", {"document_type": "Project", "document_name": CODE})
		self._daily("2026-12-31")
		logs = self._logs()
		self.assertTrue(logs)
		self.assertTrue(all(r.subject.startswith(f"Overdue: {CODE}: move to ") for r in logs))

	def test_daily_never_converts(self):
		receive_chicks(500, "2026-12-01")
		self._daily("2027-01-20")
		self.assertFalse(frappe.db.exists("Stock Entry", {"project": CODE, "purpose": "Manufacture"}))
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 0)

	def test_failing_reminders_do_not_block_other_steps(self):
		receive_chicks(500, "2026-12-01")
		errors = frappe.db.count("Error Log")
		with patch.object(reminders, "notify_due", side_effect=RuntimeError("boom")):
			self._daily("2026-12-09")
		self.assertEqual(
			frappe.db.get_value("Job Card", {"project": CODE, "livestock_week": 1}, "docstatus"), 1
		)
		self.assertEqual(frappe.db.count("Error Log"), errors + 1)

	def test_overdue_crossing_on_same_day_sends_one_log(self):
		receive_chicks(500, "2026-12-01")
		users = reminders._recipients()
		with freeze_time("2026-12-28 12:00:00"):
			reminders.notify_due("2026-12-28")
			# the same day the reminder window passes: the subject changes, the nudge must not repeat
			reminders.notify_due("2026-12-31")
		self.assertEqual(len(self._logs()), len(users))

	def test_unrelated_notification_does_not_suppress_reminder(self):
		receive_chicks(500, "2026-12-01")
		users = reminders._recipients()
		with freeze_time("2026-12-28 12:00:00"):
			for user in users:
				frappe.get_doc(
					{
						"doctype": "Notification Log",
						"for_user": user,
						"type": "Mention",
						"subject": "Someone mentioned you",
						"document_type": "Project",
						"document_name": CODE,
					}
				).insert(ignore_permissions=True)
			reminders.notify_due("2026-12-28")
		reminders_sent = [log for log in self._logs() if ": move to " in log.subject]
		self.assertEqual(len(reminders_sent), len(users))

	def test_unset_reminder_days_default_to_three(self):
		receive_chicks(500, "2026-12-01")
		frappe.db.delete("Singles", {"doctype": "Livestock Settings", "field": "stage_reminder_days"})
		frappe.clear_document_cache("Livestock Settings", "Livestock Settings")
		with freeze_time("2026-12-30 12:00:00"):
			reminders.notify_due("2026-12-30")  # 2 days past due: not yet overdue
		self.assertTrue(self._logs())
		self.assertTrue(all(not r.subject.startswith("Overdue: ") for r in self._logs()))
		frappe.db.delete("Notification Log", {"document_type": "Project", "document_name": CODE})
		with freeze_time("2026-12-31 12:00:00"):
			reminders.notify_due("2026-12-31")
		self.assertTrue(all(r.subject.startswith("Overdue: ") for r in self._logs()))
