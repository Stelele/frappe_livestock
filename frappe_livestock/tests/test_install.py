import frappe
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests import IntegrationTestCase

from frappe_livestock.install import after_install
from frappe_livestock.tests.factories import make_broiler_setup


class TestInstall(IntegrationTestCase):
	def test_after_install_sets_manufacturing_defaults(self):
		frappe.db.set_single_value("Manufacturing Settings", "disable_capacity_planning", 0)
		after_install()
		self.assertEqual(frappe.db.get_single_value("Manufacturing Settings", "disable_capacity_planning"), 1)
		self.assertTrue(frappe.get_meta("Job Card").has_field("livestock_mortality"))


class TestFactory(ERPNextTestSuite):
	def test_factory_builds_distinct_slots(self):
		first = make_broiler_setup()
		second = make_broiler_setup()
		self.assertEqual(first, second)
		self.assertEqual(len(first["brooder_slots"]), 2)
		self.assertEqual(len(first["grow_slots"]), 2)
		self.assertTrue(set(first["brooder_slots"]).isdisjoint(first["grow_slots"]))
		for slots, role in ((first["brooder_slots"], "T-Brooder"), (first["grow_slots"], "T-Grow House")):
			for slot in slots:
				parent = frappe.db.get_value("Warehouse", slot, "parent_warehouse")
				self.assertEqual(frappe.db.get_value("Warehouse", parent, "livestock_house_role"), role)
