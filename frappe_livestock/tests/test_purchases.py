import frappe
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.api import batch as batch_api
from frappe_livestock.livestock import purchases
from frappe_livestock.tests.factories import make_broiler_setup, receive_chicks

FIRST = "T-BRL-2026-11-30"
SECOND = "T-BRL-2026-12-01"


class TestPurchases(ERPNextTestSuite):
	def setUp(self):
		self.setup = make_broiler_setup()
		for slot in self.setup["brooder_slots"] + self.setup["grow_slots"]:
			frappe.db.set_value(
				"Warehouse", slot, {"livestock_occupied_by": None, "livestock_last_emptied_on": "2026-11-01"}
			)
		frappe.db.set_value(
			"Project", {"livestock_status": ["in", ["Growing", "Selling"]]}, "livestock_status", "Completed"
		)
		self.a, self.b = self.setup["brooder_slots"]

	def _purchase(self, item="T-Feed", project=None, warehouse=None):
		doc = frappe.get_doc(
			{
				"doctype": "Purchase Receipt",
				"company": self.setup["company"],
				"supplier": self.setup["supplier"],
				"posting_date": "2026-12-01",
				"set_posting_time": 1,
				"items": [
					{"item_code": item, "qty": 10, "rate": 1, "project": project, "warehouse": warehouse}
				],
			}
		)
		doc.insert(ignore_permissions=True)
		return doc.items[0]

	def _two_batches(self):
		receive_chicks(100, "2026-11-30")
		receive_chicks(100, "2026-12-01")

	def test_single_active_batch_prefilled(self):
		receive_chicks(100, "2026-11-30")
		row = self._purchase()
		self.assertEqual(row.project, FIRST)
		self.assertEqual(row.warehouse, self.a)

	def test_feed_into_ordinary_store_not_claimed_by_single_batch(self):
		receive_chicks(100, "2026-11-30")
		store = frappe.db.get_value(
			"Warehouse",
			{"company": self.setup["company"], "is_group": 0, "warehouse_name": "Stores"},
			"name",
		)
		row = self._purchase(warehouse=store)
		self.assertFalse(row.project)
		self.assertEqual(row.warehouse, store)

	def test_chosen_batch_routes_even_from_ordinary_store(self):
		receive_chicks(100, "2026-11-30")
		store = frappe.db.get_value(
			"Warehouse",
			{"company": self.setup["company"], "is_group": 0, "warehouse_name": "Stores"},
			"name",
		)
		row = self._purchase(project=FIRST, warehouse=store)
		self.assertEqual(row.warehouse, self.a)

	def test_chosen_batch_respected_with_two_active(self):
		self._two_batches()
		slot = frappe.db.get_value("Project", SECOND, "livestock_slot")
		row = self._purchase(project=SECOND)
		self.assertEqual(row.project, SECOND)
		self.assertEqual(row.warehouse, slot)

	def test_no_prefill_when_ambiguous(self):
		self._two_batches()
		self.assertFalse(self._purchase().project)

	def test_feed_for_selling_batch_goes_to_selling_warehouse(self):
		receive_chicks(100, "2026-11-30")
		frappe.db.set_value("Project", FIRST, "livestock_status", "Selling")
		row = self._purchase(project=FIRST)
		self.assertEqual(row.warehouse, self.setup["selling_warehouse"])

	def test_non_input_item_untouched(self):
		receive_chicks(100, "2026-11-30")
		row = self._purchase(item="T-Broiler")
		self.assertFalse(row.project)

	@freeze_time("2026-12-04 12:00:00")
	def test_active_batches_label_and_api(self):
		# the label's week counts from placement to today: pin today inside week 1
		receive_chicks(100, "2026-11-30")
		frappe.db.set_single_value("Livestock Settings", "company", self.setup["company"])
		(entry,) = purchases.active_batches(self.setup["company"])
		self.assertEqual(entry["project"], FIRST)
		self.assertRegex(entry["label"], rf"^{FIRST} · wk1 · {self.a}$")
		frappe.set_user("Guest")
		try:
			self.assertRaises(frappe.PermissionError, batch_api.active_batches)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(batch_api.active_batches(), purchases.active_batches(self.setup["company"]))

	def _query(self, item_code, txt=""):
		return batch_api.project_query("Project", txt, "name", 0, 20, {"item_code": item_code})

	def test_project_query_input_item_lists_batches_with_label(self):
		self._two_batches()
		frappe.db.set_single_value("Livestock Settings", "company", self.setup["company"])
		rows = self._query("T-Feed")
		self.assertEqual({r[0] for r in rows}, {FIRST, SECOND})
		self.assertTrue(all("wk" in r[1] for r in rows))

	def test_project_query_other_item_lists_ordinary_projects(self):
		if not frappe.db.exists("Project", "T-Plain Project"):
			frappe.get_doc(
				{"doctype": "Project", "project_name": "T-Plain Project", "company": self.setup["company"]}
			).insert(ignore_permissions=True)
		plain = frappe.db.get_value("Project", {"project_name": "T-Plain Project"})
		self.assertIn(plain, [r[0] for r in self._query("T-Broiler", "T-Plain")])
		self.assertNotIn(plain, [r[0] for r in self._query("T-Feed")])
