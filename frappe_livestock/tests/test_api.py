from unittest.mock import patch

import frappe
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.api import batch as batch_api
from frappe_livestock.livestock import housing, stage_change
from frappe_livestock.livestock.week_cards import close_card, close_elapsed_cards
from frappe_livestock.tests.factories import make_broiler_setup, receive_chicks, run_to_selling

CODE = "T-BRL-2026-12-01"


class TestBatchApi(ERPNextTestSuite):
	def setUp(self):
		self.setup = make_broiler_setup()
		for slot in self.setup["brooder_slots"] + self.setup["grow_slots"]:
			frappe.db.set_value(
				"Warehouse", slot, {"livestock_occupied_by": None, "livestock_last_emptied_on": "2026-11-01"}
			)
		frappe.db.set_value(
			"Project", {"livestock_status": ["in", ["Growing", "Selling"]]}, "livestock_status", "Completed"
		)
		housing.ensure_all_slot_workstations(self.setup["company"])
		frappe.db.set_single_value("Livestock Settings", "company", self.setup["company"])

	def _card(self, week):
		return frappe.get_doc("Job Card", {"project": CODE, "livestock_week": week})

	def test_log_mortality_growing_hits_open_card(self):
		receive_chicks(500, "2026-12-01")
		with freeze_time("2026-12-03 12:00:00"):
			metrics = batch_api.log_mortality(CODE, 3, "heat", "2026-12-03")
		self.assertEqual(metrics["deaths"], 3)
		self.assertEqual(metrics["alive"], 497)
		rows = self._card(1).livestock_mortality
		self.assertEqual([(str(r.date), r.qty, r.reason) for r in rows], [("2026-12-03", 3, "heat")])

		# a week later week 1 has elapsed: it is closed first, and the new death lands on week 2
		with freeze_time("2026-12-10 12:00:00"):
			batch_api.log_mortality(CODE, 2, None, "2026-12-10")
			self.assertEqual(self._card(1).docstatus, 1)
			self.assertEqual(sum(r.qty for r in self._card(2).livestock_mortality), 2)
			with self.assertRaisesRegex(frappe.ValidationError, "Week 1 is already closed"):
				batch_api.log_mortality(CODE, 1, None, "2026-12-04")
		# nothing new was created: every death is a row on an existing card
		self.assertEqual(frappe.db.count("Job Card", {"project": CODE}), 4)

	def test_log_mortality_rejects_future_and_bad_qty(self):
		receive_chicks(500, "2026-12-01")
		with freeze_time("2026-12-03 12:00:00"):
			self.assertRaises(frappe.ValidationError, batch_api.log_mortality, CODE, 0)
			self.assertRaises(frappe.ValidationError, batch_api.log_mortality, CODE, 1, None, "2026-12-05")

	def test_log_mortality_refuses_more_than_alive(self):
		receive_chicks(500, "2026-12-01")
		with freeze_time("2026-12-03 12:00:00"):
			batch_api.log_mortality(CODE, 495, None, "2026-12-03")
			with self.assertRaisesRegex(frappe.ValidationError, "Only 5 birds are alive"):
				batch_api.log_mortality(CODE, 6, None, "2026-12-03")
			self.assertEqual(batch_api.log_mortality(CODE, 5, None, "2026-12-03")["alive"], 0)

	def test_batch_overview_renders_braces_in_names(self):
		receive_chicks(500, "2026-12-01")
		with freeze_time("2026-12-03 12:00:00"):
			with patch.object(
				batch_api.stage_change,
				"move_preview",
				return_value={
					"next_role": "{A} <b>",
					"from_item": "x",
					"to_item": "y",
					"expected_date": "2026-12-03",
					"alive": 1234,
					"stage_deaths": 0,
					"inputs": [],
					"free_slots": [],
					"suggested_slot": None,
				},
			):
				overview = batch_api.batch_overview(CODE)
		self.assertIn("Move to {A} &lt;b&gt;", overview["html"])
		self.assertIn("1,234", overview["move_html"])

	def test_log_mortality_selling_issues_stock(self):
		run_to_selling(495, "2026-12-01", "2026-12-29", "2027-01-19")
		with freeze_time("2027-01-22 12:00:00"):
			metrics = batch_api.log_mortality(CODE, 2, "found dead", "2027-01-22")
		issues = frappe.get_all(
			"Stock Entry",
			filters={"project": CODE, "purpose": "Material Issue", "docstatus": 1},
			fields=["name", "remarks"],
		)
		self.assertEqual(len(issues), 1)
		self.assertEqual(issues[0].remarks, "found dead")
		self.assertEqual(metrics["deaths"], 2)
		self.assertEqual(metrics["alive"], 493)

	def _manufacture(self, stage_item):
		wo = frappe.db.get_value("Work Order", {"project": CODE, "production_item": stage_item}, "name")
		return frappe.get_doc("Stock Entry", {"work_order": wo, "purpose": "Manufacture", "docstatus": 1})

	def test_death_during_overdue_move_lands_on_last_week(self):
		receive_chicks(500, "2026-12-01")
		# day 30: week 4 (the stage's last) has ended, but the move to the grow house is not confirmed
		with freeze_time("2026-12-30 12:00:00"):
			close_elapsed_cards("2026-12-30")
			self.assertEqual([self._card(w).docstatus for w in (1, 2, 3)], [1, 1, 1])
			self.assertEqual(self._card(4).docstatus, 0)
			batch_api.log_mortality(CODE, 2, "overdue", "2026-12-30")
		rows = self._card(4).livestock_mortality
		self.assertEqual([(str(r.date), r.qty) for r in rows], [("2026-12-30", 2)])
		with freeze_time("2026-12-31 12:00:00"):
			stage_change.confirm(CODE, "2026-12-31")
		self.assertEqual(self._manufacture("T-Broiler Grower").process_loss_qty, 2)

	def test_death_after_early_move_lands_on_next_stage_first_card(self):
		receive_chicks(500, "2026-12-01")
		with freeze_time("2026-12-16 12:00:00"):
			stage_change.confirm(CODE, "2026-12-16")
		with freeze_time("2026-12-17 12:00:00"):
			batch_api.log_mortality(CODE, 1, None, "2026-12-17")
			# a death from before the move belongs to the closed old stage
			with self.assertRaisesRegex(frappe.ValidationError, "Week 3 is already closed"):
				batch_api.log_mortality(CODE, 1, None, "2026-12-15")
		rows = self._card(5).livestock_mortality
		self.assertEqual([(str(r.date), r.qty) for r in rows], [("2026-12-17", 1)])
		self.assertEqual(self._manufacture("T-Broiler Grower").process_loss_qty, 0)

	def test_set_week_task_toggles_done(self):
		receive_chicks(500, "2026-12-01")
		card = self._card(1)
		(row,) = card.livestock_week_tasks
		batch_api.set_week_task(card.name, row.name, 1)
		self.assertEqual(frappe.db.get_value("Livestock Week Task Row", row.name, "done"), 1)
		batch_api.set_week_task(card.name, row.name, 0)
		self.assertEqual(frappe.db.get_value("Livestock Week Task Row", row.name, "done"), 0)
		self.assertIn("lv-task", batch_api.week_checklist(card.name)["html"])
		close_card(card.name)
		self.assertRaises(frappe.ValidationError, batch_api.set_week_task, card.name, row.name, 1)

	def test_api_requires_role(self):
		receive_chicks(500, "2026-12-01")
		calls = (
			lambda: batch_api.batch_overview(CODE),
			lambda: batch_api.housing_overview(),
			lambda: batch_api.log_mortality(CODE, 1),
			lambda: batch_api.active_batches(),
			lambda: batch_api.set_week_task(
				self._card(1).name, self._card(1).livestock_week_tasks[0].name, 1
			),
		)
		website_user = "lv-website-user@example.com"
		if not frappe.db.exists("User", website_user):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": website_user,
					"first_name": "Web",
					"user_type": "Website User",
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		for user in ("Guest", website_user):
			frappe.set_user(user)
			try:
				for call in calls:
					self.assertRaises(frappe.PermissionError, call)
			finally:
				frappe.set_user("Administrator")

	def test_api_respects_project_user_permission(self):
		receive_chicks(500, "2026-12-01")
		other = frappe.db.get_value("Project", {"project_name": "T-Other Farm"})
		if not other:
			other = (
				frappe.get_doc(
					{"doctype": "Project", "project_name": "T-Other Farm", "company": self.setup["company"]}
				)
				.insert(ignore_permissions=True)
				.name
			)
		user = "lv-restricted@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{"doctype": "User", "email": user, "first_name": "Restricted", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.get_doc("User", user).add_roles(
			"Manufacturing User", "Stock User", "Stock Manager", "Projects User"
		)
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Project", "for_value": other}
		).insert(ignore_permissions=True)
		card = self._card(1)
		calls = (
			lambda: batch_api.batch_overview(CODE),
			lambda: batch_api.log_mortality(CODE, 1),
			lambda: batch_api.confirm_stage_change(CODE, "2026-12-01"),
			lambda: batch_api.week_checklist(card.name),
			lambda: batch_api.set_week_task(card.name, card.livestock_week_tasks[0].name, 1),
		)
		frappe.set_user(user)
		try:
			for call in calls:
				self.assertRaises(frappe.PermissionError, call)
		finally:
			frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Stock Entry", {"project": CODE}))

	def test_batch_overview_has_weeks(self):
		receive_chicks(500, "2026-12-01")
		with freeze_time("2026-12-03 12:00:00"):
			batch_api.log_mortality(CODE, 3, None, "2026-12-03")
			overview = batch_api.batch_overview(CODE)
		self.assertEqual(overview["code"], CODE)
		self.assertEqual(overview["alive"], 497)
		weeks = overview["weeks"]
		self.assertEqual([w["week"] for w in weeks], [1, 2, 3, 4, 5, 6, 7])
		first = weeks[0]
		self.assertEqual(first["card"], self._card(1).name)
		self.assertEqual((first["status"], first["tasks_done"], first["tasks_total"]), ("Open", 0, 1))
		self.assertEqual((first["deaths"], first["attachments"]), (3, []))
		# the grow stage's Work Order is still a draft, so its weeks have no card yet
		self.assertEqual({w["card"] for w in weeks[4:]}, {None})
		self.assertIn("lv-batch", overview["html"])

	def test_batch_overview_offers_due_move(self):
		receive_chicks(500, "2026-12-01")
		with freeze_time("2026-12-28 12:00:00"):
			batch_api.log_mortality(CODE, 4, None, "2026-12-28")
			overview = batch_api.batch_overview(CODE)
		move = overview["move"]
		self.assertEqual((move["from_item"], move["to_item"]), ("T-Day-Old Chick", "T-Broiler Grower"))
		self.assertEqual((move["next_role"], move["alive"], move["stage_deaths"]), ("T-Grow House", 496, 4))
		self.assertIn(move["suggested_slot"], move["free_slots"])
		self.assertEqual(set(move["free_slots"]), set(self.setup["grow_slots"]))

	def test_housing_overview_groups_slots_by_house(self):
		receive_chicks(500, "2026-12-01")
		with freeze_time("2026-12-03 12:00:00"):
			overview = batch_api.housing_overview()
		houses = {h["house"]: h for h in overview["houses"]}
		brooder = houses[frappe.db.get_value("Warehouse", self.setup["brooder_slots"][0], "parent_warehouse")]
		self.assertEqual(brooder["role"], "T-Brooder")
		self.assertEqual([s["occupied_by"] for s in brooder["slots"]].count(CODE), 1)
		self.assertIn("lv-housing", overview["html"])

	def _restricted_user(self):
		other = frappe.db.get_value("Project", {"project_name": "T-Other Farm"})
		if not other:
			other = (
				frappe.get_doc(
					{"doctype": "Project", "project_name": "T-Other Farm", "company": self.setup["company"]}
				)
				.insert(ignore_permissions=True)
				.name
			)
		user = "lv-restricted@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{"doctype": "User", "email": user, "first_name": "Restricted", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.get_doc("User", user).add_roles(
			"Manufacturing User", "Stock User", "Stock Manager", "Projects User"
		)
		if not frappe.db.exists("User Permission", {"user": user, "allow": "Project", "for_value": other}):
			frappe.get_doc(
				{"doctype": "User Permission", "user": user, "allow": "Project", "for_value": other}
			).insert(ignore_permissions=True)
		return user

	def test_housing_overview_hides_batches_the_user_cannot_read(self):
		receive_chicks(500, "2026-12-01")
		frappe.set_user(self._restricted_user())
		try:
			overview = batch_api.housing_overview()
		finally:
			frappe.set_user("Administrator")
		slots = [slot for house in overview["houses"] for slot in house["slots"] if slot["occupied"]]
		self.assertEqual(len(slots), 1)
		self.assertIsNone(slots[0]["occupied_by"])
		self.assertIsNone(slots[0]["batch_status"])
		self.assertNotIn(CODE, overview["html"])
		self.assertIn("Occupied", overview["html"])

	def test_project_query_skips_batches_the_user_cannot_read(self):
		receive_chicks(500, "2026-12-01")
		args = ("Project", "", "name", 0, 20, {"item_code": self.setup["feed_item"]})
		self.assertIn(CODE, [row[0] for row in batch_api.project_query(*args)])
		frappe.set_user(self._restricted_user())
		try:
			self.assertNotIn(CODE, [row[0] for row in batch_api.project_query(*args)])
		finally:
			frappe.set_user("Administrator")

	def test_log_death_closes_only_its_own_batchs_elapsed_cards(self):
		receive_chicks(500, "2026-12-01")
		receive_chicks(300, "2026-12-01")
		with freeze_time("2026-12-09 12:00:00"):
			batch_api.log_mortality(CODE, 1, None, "2026-12-09")
		self.assertEqual(frappe.db.get_value("Job Card", self._card(1).name, "docstatus"), 1)
		other = frappe.db.get_value("Job Card", {"project": f"{CODE}-2", "livestock_week": 1}, "docstatus")
		self.assertEqual(other, 0)

	def test_manufacturing_manager_may_open_the_batch_view(self):
		receive_chicks(500, "2026-12-01")
		user = "lv-mfg-manager@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{"doctype": "User", "email": user, "first_name": "Mfg", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.get_doc("User", user).add_roles("Manufacturing Manager", "Projects User")
		frappe.set_user(user)
		try:
			self.assertEqual(batch_api.batch_overview(CODE)["code"], CODE)
			self.assertTrue(batch_api.housing_overview()["houses"])
		finally:
			frappe.set_user("Administrator")

	def test_cancelled_batch_overview_keeps_its_location(self):
		receipt = receive_chicks(500, "2026-12-01")
		slot = frappe.db.get_value("Project", CODE, "livestock_slot")
		with freeze_time("2026-12-03 12:00:00"):
			frappe.get_doc("Purchase Receipt", receipt).cancel()
			overview = batch_api.batch_overview(CODE)
		self.assertEqual((overview["status"], overview["location"]), ("Cancelled", slot))

	def test_batch_overview_counts_future_dated_invoice(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-03 12:00:00"):
			invoice = frappe.get_doc(
				{
					"doctype": "Purchase Invoice",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"posting_date": "2027-02-01",
					"set_posting_time": 1,
					"due_date": "2027-02-01",
					"items": [{"item_code": "T-Feed", "qty": 10, "rate": 20, "project": CODE}],
				}
			)
			invoice.insert(ignore_permissions=True)
			invoice.submit()
			overview = batch_api.batch_overview(CODE)
		self.assertEqual(overview["cost_to_date"], 700)
