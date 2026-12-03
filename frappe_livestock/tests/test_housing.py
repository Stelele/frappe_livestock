import frappe
from erpnext.tests.utils import ERPNextTestSuite

from frappe_livestock.livestock import housing
from frappe_livestock.tests.factories import make_broiler_setup


class TestHousing(ERPNextTestSuite):
	def setUp(self):
		self.setup = make_broiler_setup()
		self.company = self.setup["company"]
		self.a, self.b = self.setup["brooder_slots"]
		for slot, emptied in ((self.a, "2026-11-01"), (self.b, "2026-11-20")):
			frappe.db.set_value(
				"Warehouse", slot, {"livestock_occupied_by": None, "livestock_last_emptied_on": emptied}
			)
		self.project = frappe.get_doc(
			{"doctype": "Project", "project_name": "T-Housing", "company": self.company}
		).insert(ignore_permissions=True)

	def test_pick_prefers_longest_rested(self):
		self.assertEqual(housing.pick_free_slot("T-Brooder", self.company), self.a)

	def test_pick_skips_occupied(self):
		housing.occupy(self.a, self.project.name)
		self.assertEqual(housing.pick_free_slot("T-Brooder", self.company), self.b)

	def test_no_free_slot_raises(self):
		housing.occupy(self.a, self.project.name)
		housing.occupy(self.b, self.project.name)
		with self.assertRaises(frappe.ValidationError) as ctx:
			housing.pick_free_slot("T-Brooder", self.company)
		self.assertIn("T-Brooder", str(ctx.exception))

	def test_release_frees_slot(self):
		housing.occupy(self.a, self.project.name)
		housing.release(self.a, "2026-12-01")
		values = frappe.db.get_value(
			"Warehouse", self.a, ["livestock_occupied_by", "livestock_last_emptied_on"], as_dict=True
		)
		self.assertFalse(values.livestock_occupied_by)
		self.assertEqual(str(values.livestock_last_emptied_on), "2026-12-01")

	def test_slot_gets_workstation(self):
		for slot in self.setup["brooder_slots"] + self.setup["grow_slots"]:
			self.assertEqual(frappe.db.get_value("Workstation", slot, "warehouse"), slot)
			self.assertEqual(frappe.db.get_value("Workstation", slot, "workstation_type"), "Livestock House")

	def test_workstation_with_zero_capacity_is_raised(self):
		slot = self.setup["brooder_slots"][0]
		frappe.db.set_value("Workstation", slot, "production_capacity", 0)
		frappe.get_doc("Warehouse", slot).save()
		self.assertEqual(frappe.db.get_value("Workstation", slot, "production_capacity"), 2)

	def test_housing_rows(self):
		housing.occupy(self.a, self.project.name)
		frappe.db.set_value("Project", self.project.name, "livestock_status", "Growing")
		rows = {r["slot"]: r for r in housing.housing_rows(self.company)}
		self.assertEqual(rows[self.a]["occupied_by"], self.project.name)
		self.assertEqual(rows[self.a]["role"], "T-Brooder")
		self.assertEqual(rows[self.a]["batch_status"], "Growing")
		self.assertIsNone(rows[self.b]["occupied_by"])
		self.assertIsNotNone(rows[self.b]["rested_days"])

	def test_ensure_all_recreates_workstation(self):
		frappe.delete_doc("Workstation", self.a, force=True)
		self.assertFalse(frappe.db.exists("Workstation", self.a))
		housing.ensure_all_slot_workstations(self.company)
		self.assertTrue(frappe.db.exists("Workstation", self.a))
		self.assertEqual(frappe.db.get_value("Workstation", self.a, "production_capacity"), 2)

	def test_ensure_all_raises_slot_capacity_to_two(self):
		frappe.db.set_value("Workstation", self.a, "production_capacity", 1)
		housing.ensure_all_slot_workstations(self.company)
		self.assertEqual(frappe.db.get_value("Workstation", self.a, "production_capacity"), 2)
