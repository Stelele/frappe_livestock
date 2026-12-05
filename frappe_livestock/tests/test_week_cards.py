import frappe
from erpnext.manufacturing.doctype.work_order.work_order import get_upstream_process_loss, stop_unstop
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time
from frappe.utils import get_datetime

from frappe_livestock.livestock import stage_change
from frappe_livestock.livestock.week_cards import (
	close_card,
	close_elapsed_cards,
	week_bounds,
	week_summaries,
)
from frappe_livestock.tests.factories import make_broiler_setup, receive_chicks

CODE = "T-BRL-2026-12-01"


class TestWeekCards(ERPNextTestSuite):
	def setUp(self):
		self.setup = make_broiler_setup()
		self.a, self.b = self.setup["brooder_slots"]
		for slot in self.setup["brooder_slots"] + self.setup["grow_slots"]:
			frappe.db.set_value(
				"Warehouse", slot, {"livestock_occupied_by": None, "livestock_last_emptied_on": "2026-11-01"}
			)
		# side B rested less, so the first batch goes to side A
		frappe.db.set_value("Warehouse", self.b, "livestock_last_emptied_on", "2026-11-20")

	def _card(self, project, week):
		return frappe.db.get_value("Job Card", {"project": project, "livestock_week": week}, "name")

	def _log_deaths(self, card_name, qty, on="2026-12-03"):
		card = frappe.get_doc("Job Card", card_name)
		card.append("livestock_mortality", {"date": on, "qty": qty, "reason": "test"})
		card.save(ignore_permissions=True)
		return card

	def test_week_bounds(self):
		receive_chicks(500, "2026-12-01")
		self.assertEqual(
			week_bounds(CODE, 2),
			(get_datetime("2026-12-08 00:00:00"), get_datetime("2026-12-14 23:59:59")),
		)

	def test_card_gets_week_and_tasks(self):
		receive_chicks(500, "2026-12-01")
		card = frappe.get_doc("Job Card", self._card(CODE, 2))
		self.assertEqual(card.livestock_week, 2)
		self.assertEqual([(t.task, t.done) for t in card.livestock_week_tasks], [("Vaccinate Gumboro", 0)])
		self.assertEqual(
			[t.task for t in frappe.get_doc("Job Card", self._card(CODE, 1)).livestock_week_tasks],
			["Check brooder temp"],
		)

	def test_close_card_books_week_deaths(self):
		receive_chicks(500, "2026-12-01")
		name = self._card(CODE, 1)
		self._log_deaths(name, 3)
		close_card(name)

		card = frappe.get_doc("Job Card", name)
		self.assertEqual(card.docstatus, 1)
		self.assertEqual(card.total_completed_qty, 497)
		self.assertEqual(card.process_loss_qty, 3)
		self.assertEqual(len(card.time_logs), 1)
		log = card.time_logs[0]
		self.assertEqual(get_datetime(log.from_time), get_datetime("2026-12-01 00:00:00"))
		self.assertEqual(get_datetime(log.to_time), get_datetime("2026-12-07 23:59:59"))
		# the next week starts with the survivors
		self.assertEqual(frappe.db.get_value("Job Card", self._card(CODE, 2), "for_quantity"), 497)

		close_card(name)  # idempotent
		self.assertEqual(len(frappe.get_doc("Job Card", name).time_logs), 1)

	def test_close_card_replaces_copied_time_logs(self):
		receive_chicks(500, "2026-12-01")
		name = self._card(CODE, 1)
		self._log_deaths(name, 3)
		card = frappe.get_doc("Job Card", name)
		# as an amended card would carry over from its cancelled original
		card.append(
			"time_logs",
			{"from_time": "2026-12-01 00:00:00", "to_time": "2026-12-07 23:59:59", "completed_qty": 497},
		)
		card.flags.ignore_permissions = True
		card.save()
		close_card(name)

		card = frappe.get_doc("Job Card", name)
		self.assertEqual(len(card.time_logs), 1)
		self.assertEqual((card.total_completed_qty, card.process_loss_qty), (497, 3))
		self.assertEqual(frappe.db.get_value("Job Card", self._card(CODE, 2), "for_quantity"), 497)

	def test_each_week_books_only_its_own_deaths(self):
		receive_chicks(500, "2026-12-01")
		self._log_deaths(self._card(CODE, 1), 3)
		close_card(self._card(CODE, 1))
		self._log_deaths(self._card(CODE, 2), 2, on="2026-12-09")
		close_card(self._card(CODE, 2))

		week2 = frappe.get_doc("Job Card", self._card(CODE, 2))
		self.assertEqual(
			(week2.for_quantity, week2.total_completed_qty, week2.process_loss_qty), (497, 495, 2)
		)
		# ERPNext's stage loss is the sum of the weeks' deaths
		wo = frappe.get_doc("Work Order", week2.work_order)
		self.assertEqual(get_upstream_process_loss(wo), 5)

	def test_unticked_tasks_do_not_block_close(self):
		receive_chicks(500, "2026-12-01")
		close_card(self._card(CODE, 1))
		name = self._card(CODE, 2)
		close_card(name)
		card = frappe.get_doc("Job Card", name)
		self.assertEqual(card.docstatus, 1)
		self.assertEqual([(t.task, t.done) for t in card.livestock_week_tasks], [("Vaccinate Gumboro", 0)])

	def test_mortality_over_alive_rejected(self):
		receive_chicks(500, "2026-12-01")
		name = self._card(CODE, 1)
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._log_deaths(name, 600)
		self.assertIn("Mortality (600) exceeds birds alive (500)", str(ctx.exception))

		with self.assertRaises(frappe.ValidationError):
			self._log_deaths(name, 0)
		self.assertFalse(frappe.get_doc("Job Card", name).livestock_mortality)

	def test_concurrent_batches_cards_close(self):
		receive_chicks(500, "2026-12-01")
		receive_chicks(300, "2026-12-01")
		first, second = self._card(CODE, 1), self._card(f"{CODE}-2", 1)
		close_card(first)
		close_card(second)
		self.assertEqual(frappe.db.get_value("Job Card", first, ["docstatus", "workstation"]), (1, self.a))
		self.assertEqual(frappe.db.get_value("Job Card", second, ["docstatus", "workstation"]), (1, self.b))

	def test_close_card_early_caps_to_time(self):
		receive_chicks(500, "2026-12-01")
		name = self._card(CODE, 1)
		close_card(name, on=get_datetime("2026-12-05 10:00:00"))
		log = frappe.get_doc("Job Card", name).time_logs[0]
		self.assertEqual(get_datetime(log.to_time), get_datetime("2026-12-05 10:00:00"))

	def test_owner_submits_card_mid_week(self):
		receive_chicks(500, "2026-12-01")
		name = self._card(CODE, 1)
		with freeze_time("2026-12-04 10:00:00"):
			card = self._log_deaths(name, 2)
			# the owner presses Submit on the form: no time log was written by hand
			card.submit()

		card = frappe.get_doc("Job Card", name)
		self.assertEqual(card.docstatus, 1)
		self.assertEqual(len(card.time_logs), 1)
		log = card.time_logs[0]
		self.assertEqual(get_datetime(log.from_time), get_datetime("2026-12-01 00:00:00"))
		self.assertEqual(get_datetime(log.to_time), get_datetime("2026-12-04 10:00:00"))
		self.assertEqual(card.process_loss_qty, 2)
		self.assertEqual(card.total_completed_qty, 498)
		self.assertEqual(frappe.db.get_value("Job Card", self._card(CODE, 2), "for_quantity"), 498)

	def test_close_elapsed_cards_only_past_weeks(self):
		receive_chicks(500, "2026-12-01")
		closed = close_elapsed_cards("2026-12-09")
		self.assertEqual(closed, [self._card(CODE, 1)])
		self.assertEqual(frappe.db.get_value("Job Card", self._card(CODE, 1), "docstatus"), 1)
		for week in (2, 3, 4):
			self.assertEqual(frappe.db.get_value("Job Card", self._card(CODE, week), "docstatus"), 0)

	def test_one_stuck_card_does_not_block_others(self):
		receive_chicks(500, "2026-12-01")
		receive_chicks(300, "2026-12-01")
		stuck, other = self._card(CODE, 1), self._card(f"{CODE}-2", 1)
		# a stopped Work Order refuses its job cards' submit; this batch sorts first
		stop_unstop(frappe.db.get_value("Job Card", stuck, "work_order"), "Stopped")
		errors = frappe.db.count("Error Log")

		closed = close_elapsed_cards("2026-12-09")

		self.assertEqual(closed, [other])
		self.assertEqual(frappe.db.get_value("Job Card", other, "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("Job Card", stuck, "docstatus"), 0)
		self.assertFalse(frappe.get_doc("Job Card", stuck).time_logs)
		self.assertEqual(frappe.db.count("Error Log"), errors + 1)
		self.assertTrue(frappe.db.exists("Error Log", {"method": ["like", f"%{stuck}%"]}))

	def test_card_without_project_does_not_abort_sweep(self):
		receive_chicks(500, "2026-12-01")
		receive_chicks(300, "2026-12-01")
		orphan, other = self._card(CODE, 1), self._card(f"{CODE}-2", 1)
		frappe.db.set_value("Job Card", orphan, "project", None)

		closed = close_elapsed_cards("2026-12-09")

		self.assertEqual(closed, [other])
		self.assertEqual(frappe.db.get_value("Job Card", orphan, "docstatus"), 0)

	def test_week_closed_after_as_of_shows_open(self):
		receive_chicks(500, "2026-12-01")
		close_card(self._card(CODE, 1))

		weeks = week_summaries(CODE, "2026-12-10", 7, as_of="2026-12-05")

		self.assertEqual((weeks[0]["status"], weeks[0]["tasks_done"]), ("Open", None))
		self.assertEqual(weeks[1]["status"], "Upcoming")
		# as of a later date (or today) the week reads closed, with its ticks
		later = week_summaries(CODE, "2026-12-10", 7, as_of="2026-12-10")
		self.assertEqual((later[0]["status"], later[0]["tasks_done"]), ("Closed", 0))
		self.assertEqual(week_summaries(CODE, "2026-12-10", 7)[0]["status"], "Closed")

	def test_week_deaths_cut_to_as_of(self):
		receive_chicks(500, "2026-12-01")
		name = self._card(CODE, 1)
		self._log_deaths(name, 2, "2026-12-03")
		self._log_deaths(name, 5, "2026-12-10")

		weeks = week_summaries(CODE, "2026-12-10", 7, as_of="2026-12-05")

		self.assertEqual(weeks[0]["deaths"], 2)
		# the desk path (no as_of) still counts the whole card
		self.assertEqual(week_summaries(CODE, "2026-12-10", 7)[0]["deaths"], 7)

	def test_week_close_rebuilt_from_stage_move(self):
		receive_chicks(500, "2026-12-01")
		with freeze_time("2026-12-16 12:00:00"):
			stage_change.confirm(CODE, "2026-12-16")

		weeks = week_summaries(CODE, "2026-12-20", 7, as_of="2026-12-16")

		# the early move closed week 3 on its day; week 4 never started
		self.assertEqual([w["status"] for w in weeks[:4]], ["Closed", "Closed", "Closed", "Upcoming"])

	def test_stage_last_week_open_until_late_move(self):
		receive_chicks(500, "2026-12-01")
		with freeze_time("2026-12-31 12:00:00"):
			stage_change.confirm(CODE, "2026-12-31")

		weeks = week_summaries(CODE, "2026-12-31", 7, as_of="2026-12-30")

		# week 4 ended on the 28th, but its card stayed open until the move on the 31st
		self.assertEqual([w["status"] for w in weeks[:4]], ["Closed", "Closed", "Closed", "Open"])
