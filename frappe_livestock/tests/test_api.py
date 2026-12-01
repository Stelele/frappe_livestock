import frappe
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.api import batch as batch_api
from frappe_livestock.livestock import housing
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

	def test_api_requires_role(self):
		receive_chicks(500, "2026-12-01")
		calls = (
			lambda: batch_api.batch_overview(CODE),
			lambda: batch_api.housing_overview(),
			lambda: batch_api.log_mortality(CODE, 1),
			lambda: batch_api.active_batches(),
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
