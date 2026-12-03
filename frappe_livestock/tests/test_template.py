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
		self.assertEqual(frappe.db.get_value("BOM", old, ["is_default", "is_active"]), (0, 1))

	def test_gap_between_stages_rejected(self):
		doc = frappe.get_doc("Livestock Template", self.template)
		doc.stages[1].start_week = 6
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_week_task_outside_stages_rejected(self):
		doc = frappe.get_doc("Livestock Template", self.template)
		doc.append("week_tasks", {"week": 9, "task": "Never happens"})
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_bom_company_is_livestock_settings_company(self):
		company = self.setup["company"]
		other = frappe.db.get_value("Company", {"name": ["!=", company]}, "name")
		frappe.db.set_single_value("Livestock Settings", "company", company)
		frappe.defaults.set_user_default("company", other)
		self.addCleanup(frappe.defaults.clear_user_default, "company")
		self.addCleanup(frappe.clear_document_cache, "Livestock Template", self.template)
		doc = frappe.get_doc("Livestock Template", self.template)
		doc.stages[1].end_week = 8
		doc.save()
		doc.reload()
		self.assertEqual(frappe.db.get_value("BOM", doc.stages[1].bom, "company"), company)

	def _new_template(self, **values):
		return frappe.get_doc(
			{
				"doctype": "Livestock Template",
				"template_name": "T-Bad Template",
				"batch_prefix": "T-BAD",
				"stocking_item": "T-Day-Old Chick",
				"selling_warehouse": self.setup["selling_warehouse"],
				"stages": [
					{
						"stage_item": "T-Broiler Grower",
						"from_item": "T-Day-Old Chick",
						"start_week": 1,
						"end_week": 4,
						"house_role": "T-Brooder",
					}
				],
				**values,
			}
		)

	def test_template_needs_a_stage(self):
		with self.assertRaisesRegex(frappe.ValidationError, "at least one stage"):
			self._new_template(stages=[]).insert(ignore_permissions=True)

	def test_stocking_item_must_be_batch_tracked(self):
		item = "T-Untracked Chick"
		if not frappe.db.exists("Item", item):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": item,
					"item_name": item,
					"item_group": "All Item Groups",
					"stock_uom": "Nos",
					"is_stock_item": 1,
				}
			).insert(ignore_permissions=True)
		doc = self._new_template(stocking_item=item)
		doc.stages[0].from_item = item
		with self.assertRaisesRegex(frappe.ValidationError, f"Stocking item {item} must be batch tracked"):
			doc.insert(ignore_permissions=True)

	def test_first_stage_must_start_in_week_one(self):
		doc = self._new_template()
		doc.stages[0].start_week = 2
		with self.assertRaisesRegex(frappe.ValidationError, "must start in week 1"):
			doc.insert(ignore_permissions=True)

	def test_stage_end_week_before_start_rejected(self):
		doc = self._new_template()
		doc.stages[0].end_week = 0
		with self.assertRaisesRegex(frappe.ValidationError, "end week cannot be before start week"):
			doc.insert(ignore_permissions=True)
