import frappe
from frappe.tests import IntegrationTestCase

from frappe_livestock.install import after_install


class TestInstall(IntegrationTestCase):
	def test_after_install_sets_manufacturing_defaults(self):
		frappe.db.set_single_value("Manufacturing Settings", "disable_capacity_planning", 0)
		after_install()
		self.assertEqual(frappe.db.get_single_value("Manufacturing Settings", "disable_capacity_planning"), 1)
		self.assertTrue(frappe.get_meta("Job Card").has_field("livestock_mortality"))
