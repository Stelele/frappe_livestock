import frappe
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.livestock import housing, stage_change
from frappe_livestock.tests.factories import make_three_stage_setup, receive_chicks

CODE = "T-TRI-2026-12-01"


class TestThreeStageTemplate(ERPNextTestSuite):
	def setUp(self):
		self.setup = make_three_stage_setup()
		for slot in self.setup["brooder_slots"] + self.setup["grow_slots"]:
			frappe.db.set_value(
				"Warehouse", slot, {"livestock_occupied_by": None, "livestock_last_emptied_on": "2026-11-01"}
			)
		frappe.db.set_value(
			"Project", {"livestock_status": ["in", ["Growing", "Selling"]]}, "livestock_status", "Completed"
		)
		housing.ensure_all_slot_workstations(self.setup["company"])

	def _card(self, week):
		return frappe.db.get_value("Job Card", {"project": CODE, "livestock_week": week}, "name")

	def _log_deaths(self, week, qty, on):
		card = frappe.get_doc("Job Card", self._card(week))
		card.append("livestock_mortality", {"date": on, "qty": qty, "reason": "test"})
		card.save(ignore_permissions=True)

	def _confirm(self, on):
		with freeze_time(f"{on} 12:00:00"):
			return stage_change.confirm(CODE, on)

	def _fg(self, name):
		(row,) = [r for r in frappe.get_doc("Stock Entry", name).items if r.is_finished_item]
		return row

	def test_placement_to_selling_through_a_middle_stage(self):
		receive_chicks(500, "2026-12-01", item_code="T-Tri Chick")
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 0)

		# each stage books exactly its own logged deaths as loss
		self._log_deaths(1, 3, "2026-12-03")

		first = self._confirm("2026-12-15")
		self.assertEqual(frappe.get_doc("Stock Entry", first).process_loss_qty, 3)
		self.assertEqual(self._fg(first).qty, 497)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 1)

		self._log_deaths(3, 4, "2026-12-17")
		second = self._confirm("2026-12-29")
		self.assertEqual(frappe.get_doc("Stock Entry", second).process_loss_qty, 4)
		self.assertEqual(self._fg(second).qty, 493)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 2)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Growing")

		self._log_deaths(5, 2, "2027-01-02")
		third = self._confirm("2027-01-12")
		self.assertEqual(frappe.get_doc("Stock Entry", third).process_loss_qty, 2)
		fg = self._fg(third)
		self.assertEqual(
			(fg.item_code, fg.qty, fg.t_warehouse), ("T-Tri Bird", 491, self.setup["selling_warehouse"])
		)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Selling")
