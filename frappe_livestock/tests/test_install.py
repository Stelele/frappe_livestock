import frappe
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests import IntegrationTestCase

from frappe_livestock.install import after_install, after_migrate
from frappe_livestock.tests.factories import make_broiler_setup


class TestInstall(IntegrationTestCase):
	def test_after_install_sets_manufacturing_defaults(self):
		frappe.db.set_single_value("Manufacturing Settings", "disable_capacity_planning", 0)
		after_install()
		self.assertEqual(frappe.db.get_single_value("Manufacturing Settings", "disable_capacity_planning"), 1)
		self.assertTrue(frappe.get_meta("Job Card").has_field("livestock_mortality"))

	def test_after_migrate_shows_purchase_row_project(self):
		# the batch picker lives in the row's accounting dimensions section, hidden while they are off
		from erpnext.accounts.doctype.accounts_settings.accounts_settings import (
			toggle_accounting_dimension_sections,
		)

		frappe.db.set_single_value("Accounts Settings", "enable_accounting_dimensions", 0)
		toggle_accounting_dimension_sections(True)
		frappe.clear_cache(doctype="Purchase Receipt Item")
		self.assertTrue(
			frappe.get_meta("Purchase Receipt Item").get_field("accounting_dimensions_section").hidden
		)

		after_migrate()

		self.assertEqual(frappe.db.get_single_value("Accounts Settings", "enable_accounting_dimensions"), 1)
		frappe.clear_cache(doctype="Purchase Receipt Item")
		self.assertFalse(
			frappe.get_meta("Purchase Receipt Item").get_field("accounting_dimensions_section").hidden
		)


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


class TestReminderDefault(IntegrationTestCase):
	def _unset(self):
		frappe.db.delete("Singles", {"doctype": "Livestock Settings", "field": "stage_reminder_days"})
		frappe.clear_document_cache("Livestock Settings", "Livestock Settings")

	def test_unset_reminder_days_are_seeded_and_default_to_three(self):
		from frappe_livestock.install import set_defaults

		self._unset()
		set_defaults()
		self.assertEqual(frappe.db.get_single_value("Livestock Settings", "stage_reminder_days"), 3)

	def test_explicit_zero_stays_zero(self):
		from frappe_livestock.install import set_defaults

		frappe.db.set_single_value("Livestock Settings", "stage_reminder_days", 0)
		set_defaults()
		self.assertEqual(frappe.db.get_single_value("Livestock Settings", "stage_reminder_days"), 0)
