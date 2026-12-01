import frappe
from erpnext.tests.utils import ERPNextTestSuite

from frappe_livestock.tests.factories import make_broiler_setup


class TestTemplateSync(ERPNextTestSuite):
	def setUp(self):
		self.setup = make_broiler_setup()
		self.template = self.setup["template"]

	def test_sync_creates_week_operations(self):
		for week in range(1, 8):
			self.assertTrue(frappe.db.exists("Operation", f"T-Broiler W{week:02d}"))
		self.assertIn("Vaccinate Gumboro", frappe.db.get_value("Operation", "T-Broiler W02", "description"))

	def test_sync_creates_stage_boms(self):
		doc = frappe.get_doc("Livestock Template", self.template)
		bom = frappe.get_doc("BOM", doc.stages[0].bom)
		self.assertEqual(bom.item, "T-Broiler Grower")
		self.assertEqual([(r.item_code, r.qty) for r in bom.items], [("T-Day-Old Chick", 1)])
		self.assertEqual([r.operation for r in bom.operations], [f"T-Broiler W0{i}" for i in range(1, 5)])
		self.assertEqual([r.sequence_id for r in bom.operations], [1, 2, 3, 4])
		for row in bom.operations:
			self.assertEqual(row.workstation_type, "Livestock House")
			self.assertFalse(row.workstation)
		self.assertEqual(bom.process_loss_percentage, 0)
		self.assertEqual(bom.docstatus, 1)
		self.assertEqual(bom.is_default, 1)

	def test_resave_unchanged_template_keeps_bom(self):
		doc = frappe.get_doc("Livestock Template", self.template)
		before = [s.bom for s in doc.stages]
		doc.save()
		doc.reload()
		self.assertEqual(before, [s.bom for s in doc.stages])

	def test_changed_stage_makes_new_default_bom(self):
		doc = frappe.get_doc("Livestock Template", self.template)
		old = doc.stages[1].bom
		doc.stages[1].end_week = 8
		doc.save()
		doc.reload()
		self.assertNotEqual(old, doc.stages[1].bom)
		self.assertEqual(frappe.db.get_value("BOM", old, ["is_default", "is_active"]), (0, 0))

	def test_gap_between_stages_rejected(self):
		doc = frappe.get_doc("Livestock Template", self.template)
		doc.stages[1].start_week = 6
		self.assertRaises(frappe.ValidationError, doc.save)
