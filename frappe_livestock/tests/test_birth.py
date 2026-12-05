import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry
from erpnext.tests.utils import ERPNextTestSuite

from frappe_livestock.livestock.week_cards import close_card
from frappe_livestock.tests.factories import make_broiler_setup, receive_chicks

CODE = "T-BRL-2026-12-01"


class TestBirth(ERPNextTestSuite):
	def setUp(self):
		self.setup = make_broiler_setup()
		self.a, self.b = self.setup["brooder_slots"]
		slots = self.setup["brooder_slots"] + self.setup["grow_slots"]
		for slot in slots:
			frappe.db.set_value(
				"Warehouse", slot, {"livestock_occupied_by": None, "livestock_last_emptied_on": "2026-11-01"}
			)
		# side B rested less, so the first batch goes to side A
		frappe.db.set_value("Warehouse", self.b, "livestock_last_emptied_on", "2026-11-20")

	def _prior_flock(self, qty, on, weeks=4):
		"""A flock placed on `on` with its week cards closed: real time-log rows on its side."""
		receipt = receive_chicks(qty, on)
		project = frappe.db.get_value(
			"Purchase Receipt Item", {"parent": receipt, "project": ["is", "set"]}, "project"
		)
		for week in range(1, weeks + 1):
			card = frappe.db.get_value(
				"Job Card", {"project": project, "livestock_week": week, "docstatus": 0}, "name"
			)
			if card:
				close_card(card)
		return project

	def _vacate(self, *slots):
		for slot in slots:
			frappe.db.set_value("Warehouse", slot, "livestock_occupied_by", None)

	def _work_orders(self, project):
		return frappe.get_all(
			"Work Order",
			filters={"project": project},
			fields=["name", "production_item", "qty", "docstatus", "production_plan"],
			order_by="planned_start_date",
		)

	def test_receipt_creates_project_and_batch(self):
		pr = frappe.get_doc("Purchase Receipt", receive_chicks(500, "2026-12-01"))
		project = frappe.get_doc("Project", CODE)
		self.assertEqual(project.livestock_placed_qty, 500)
		self.assertEqual(project.livestock_status, "Growing")
		self.assertEqual(project.livestock_stage_idx, 0)
		self.assertEqual(project.livestock_template, self.setup["template"])
		self.assertEqual(str(project.livestock_placement_date), "2026-12-01")
		self.assertEqual(project.livestock_slot, self.a)
		self.assertEqual(frappe.db.get_value("Batch", f"{CODE}-DOC", "livestock_project"), CODE)

		row = pr.items[0]
		self.assertEqual(row.project, CODE)
		self.assertEqual(row.batch_no, f"{CODE}-DOC")
		self.assertEqual(row.warehouse, self.a)
		self.assertEqual(frappe.db.get_value("Warehouse", self.a, "livestock_occupied_by"), CODE)
		self.assertEqual(
			frappe.db.get_value(
				"Stock Ledger Entry",
				{"voucher_no": pr.name, "is_cancelled": 0},
				["warehouse", "actual_qty", "project"],
			),
			(self.a, 500, CODE),
		)

	def test_batch_typed_into_receipt_dialog_is_replaced(self):
		# ERPNext's Add Batch Nos dialog saves a bundle for the user's own batch number on the row
		from erpnext.stock.doctype.batch.batch import get_batch_qty
		from erpnext.stock.doctype.serial_and_batch_bundle.test_serial_and_batch_bundle import (
			make_serial_batch_bundle,
		)

		item = "T-Day-Old Chick"
		if not frappe.db.exists("Batch", "T-HATCH-1"):
			frappe.get_doc({"doctype": "Batch", "batch_id": "T-HATCH-1", "item": item}).insert(
				ignore_permissions=True
			)
		bundle = make_serial_batch_bundle(
			{
				"item_code": item,
				"warehouse": self.setup["selling_warehouse"],
				"voucher_type": "Purchase Receipt",
				"qty": 500,
				"rate": 1,
				"batches": frappe._dict({"T-HATCH-1": 500}),
				"company": self.setup["company"],
				"do_not_submit": True,
			}
		)
		pr = frappe.get_doc(
			{
				"doctype": "Purchase Receipt",
				"company": self.setup["company"],
				"supplier": self.setup["supplier"],
				"posting_date": "2026-12-01",
				"set_posting_time": 1,
				"items": [{"item_code": item, "qty": 500, "rate": 1, "serial_and_batch_bundle": bundle.name}],
			}
		)
		pr.insert(ignore_permissions=True)
		pr.submit()

		self.assertEqual(pr.items[0].batch_no, f"{CODE}-DOC")
		self.assertEqual(get_batch_qty(f"{CODE}-DOC", self.a), 500)
		self.assertFalse(get_batch_qty("T-HATCH-1"))

	def test_receipt_creates_stage_work_orders(self):
		receive_chicks(500, "2026-12-01")
		plan = frappe.db.get_value("Project", CODE, "livestock_production_plan")
		self.assertTrue(plan)
		self.assertEqual(frappe.db.get_value("Production Plan", plan, "project"), CODE)

		work_orders = self._work_orders(CODE)
		self.assertEqual(len(work_orders), 2)
		first, second = work_orders
		self.assertEqual(first.production_item, "T-Broiler Grower")
		self.assertEqual(first.qty, 500)
		self.assertEqual(first.docstatus, 1)
		self.assertEqual(second.production_item, "T-Broiler")
		self.assertEqual(second.docstatus, 0)
		self.assertEqual({first.production_plan, second.production_plan}, {plan})

		wo = frappe.get_doc("Work Order", first.name)
		self.assertEqual(wo.source_warehouse, self.a)
		self.assertEqual(wo.skip_transfer, 1)
		self.assertEqual(str(wo.planned_start_date)[:10], "2026-12-01")
		self.assertEqual({op.workstation for op in wo.operations}, {self.a})
		self.assertEqual(frappe.db.count("Job Card", {"work_order": first.name}), 4)
		self.assertEqual(
			set(frappe.get_all("Job Card", filters={"work_order": first.name}, pluck="workstation")), {self.a}
		)
		# only the -DOC batch exists: later stage batches are made at stage change
		self.assertEqual(
			frappe.get_all("Batch", filters={"livestock_project": CODE}, pluck="name"), [f"{CODE}-DOC"]
		)
		self.assertFalse(
			frappe.db.exists("Batch", {"item": "T-Broiler Grower", "reference_name": first.name})
		)

		later = frappe.get_doc("Work Order", second.name)
		self.assertEqual(str(later.planned_start_date)[:10], "2026-12-29")
		self.assertEqual(later.fg_warehouse, self.setup["selling_warehouse"])

	def test_same_day_batches_get_suffix(self):
		receive_chicks(500, "2026-12-01")
		pr = frappe.get_doc("Purchase Receipt", receive_chicks(300, "2026-12-01"))
		self.assertEqual(pr.items[0].project, f"{CODE}-2")
		self.assertEqual(pr.items[0].warehouse, self.b)
		self.assertEqual(frappe.db.get_value("Warehouse", self.b, "livestock_occupied_by"), f"{CODE}-2")
		self.assertEqual(frappe.db.get_value("Batch", f"{CODE}-2-DOC", "livestock_project"), f"{CODE}-2")

	def test_third_batch_without_slot_fails_cleanly(self):
		receive_chicks(500, "2026-12-01")
		receive_chicks(300, "2026-12-01")
		receipts = frappe.db.count("Purchase Receipt")
		with self.assertRaises(frappe.ValidationError) as ctx:
			receive_chicks(200, "2026-12-01")
		self.assertIn("T-Brooder", str(ctx.exception))
		# no rollback here: nothing may have been created before the slot check failed
		self.assertFalse(frappe.db.exists("Project", f"{CODE}-3"))
		self.assertFalse(frappe.db.exists("Batch", f"{CODE}-3-DOC"))
		self.assertEqual(frappe.db.count("Purchase Receipt"), receipts)

	def test_backdated_receipt_into_a_side_with_later_history_is_refused(self):
		# both sides held a flock whose week cards run past the backdated arrival (to 2026-12-05/06)
		self._prior_flock(100, "2026-11-29", weeks=1)
		self._prior_flock(100, "2026-11-30", weeks=1)
		self._vacate(*self.setup["brooder_slots"])
		receipts = frappe.db.count("Purchase Receipt")

		with self.assertRaises(frappe.ValidationError) as ctx:
			receive_chicks(200, "2026-12-01")

		message = str(ctx.exception)
		self.assertIn("T-Brooder Side", message)
		self.assertIn("2026-12-01", message)
		# a refusal before placement creates nothing
		self.assertFalse(frappe.db.exists("Project", CODE))
		self.assertFalse(frappe.db.exists("Batch", f"{CODE}-DOC"))
		self.assertEqual(frappe.db.count("Purchase Receipt"), receipts)

	def test_backdated_receipt_falls_back_to_a_clean_side(self):
		# side A's history runs to 2026-12-02, past the arrival; side B is clean
		self._prior_flock(100, "2026-11-05")
		self._vacate(self.a)

		receipt = receive_chicks(200, "2026-12-01")
		project = frappe.db.get_value(
			"Purchase Receipt Item", {"parent": receipt, "project": ["is", "set"]}, "project"
		)
		self.assertEqual(project, CODE)
		self.assertEqual(frappe.db.get_value("Project", project, "livestock_slot"), self.b)
		self.assertEqual(frappe.db.get_value("Warehouse", self.b, "livestock_occupied_by"), project)

	def test_receipt_adjoining_a_prior_flock_is_allowed(self):
		# the prior flock's last week ends 2026-11-28: back-to-back, not overlapping
		self._prior_flock(100, "2026-11-01")
		self._vacate(self.a)
		frappe.db.set_value("Warehouse", self.b, "livestock_occupied_by", "T-Other")

		receipt = receive_chicks(200, "2026-11-29")
		project = frappe.db.get_value(
			"Purchase Receipt Item", {"parent": receipt, "project": ["is", "set"]}, "project"
		)
		self.assertEqual(project, "T-BRL-2026-11-29")
		self.assertEqual(frappe.db.get_value("Project", project, "livestock_slot"), self.a)

	def test_cancel_receipt_before_any_stage_entry_cascades(self):
		pr = frappe.get_doc("Purchase Receipt", receive_chicks(500, "2026-12-01"))
		plan = frappe.db.get_value("Project", CODE, "livestock_production_plan")
		pr.cancel()

		project = frappe.get_doc("Project", CODE)
		self.assertEqual(project.livestock_status, "Cancelled")
		self.assertEqual(project.status, "Cancelled")
		self.assertFalse(frappe.db.get_value("Warehouse", self.a, "livestock_occupied_by"))
		self.assertEqual(frappe.db.get_value("Production Plan", plan, "docstatus"), 2)
		self.assertFalse(frappe.db.exists("Work Order", {"project": CODE, "docstatus": ["<", 2]}))
		self.assertFalse(frappe.db.exists("Job Card", {"project": CODE, "docstatus": 0}))

	def test_cancel_receipt_after_stage_entry_blocked(self):
		pr = frappe.get_doc("Purchase Receipt", receive_chicks(500, "2026-12-01"))
		wo = self._work_orders(CODE)[0].name
		entry = frappe.get_doc(make_stock_entry(wo, "Material Transfer for Manufacture", 10))
		entry.posting_date = "2026-12-01"
		entry.set_posting_time = 1
		entry.items[0].batch_no = f"{CODE}-DOC"
		entry.items[0].use_serial_batch_fields = 1
		entry.items[0].t_warehouse = self.a
		entry.insert(ignore_permissions=True)
		entry.submit()

		with self.assertRaises(frappe.ValidationError) as ctx:
			pr.cancel()
		self.assertIn("stage stock entries", str(ctx.exception))
		self.assertEqual(frappe.db.get_value("Purchase Receipt", pr.name, "docstatus"), 1)

	def test_two_stocking_rows_rejected(self):
		doc = frappe.get_doc(
			{
				"doctype": "Purchase Receipt",
				"company": self.setup["company"],
				"supplier": self.setup["supplier"],
				"items": [
					{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1},
					{"item_code": "T-Day-Old Chick", "qty": 50, "rate": 1},
				],
			}
		)
		with self.assertRaises(frappe.ValidationError):
			doc.insert(ignore_permissions=True)
		self.assertFalse(frappe.db.exists("Project", CODE))

	def test_draft_save_creates_nothing(self):
		doc = frappe.get_doc(
			{
				"doctype": "Purchase Receipt",
				"company": self.setup["company"],
				"supplier": self.setup["supplier"],
				"posting_date": "2026-12-01",
				"set_posting_time": 1,
				"items": [{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}],
			}
		).insert(ignore_permissions=True)
		self.assertFalse(doc.items[0].project)
		self.assertFalse(doc.items[0].batch_no)
		self.assertFalse(frappe.db.exists("Project", CODE))
		self.assertFalse(frappe.db.exists("Batch", f"{CODE}-DOC"))
		for slot in self.setup["brooder_slots"]:
			self.assertFalse(frappe.db.get_value("Warehouse", slot, "livestock_occupied_by"))

		# two drafts cannot claim the same slot: each submit claims its own
		other = frappe.copy_doc(doc).insert(ignore_permissions=True)
		doc.submit()
		other.submit()
		self.assertEqual({doc.items[0].warehouse, other.items[0].warehouse}, {self.a, self.b})

	def test_draft_save_without_free_slot_fails_early(self):
		for slot in self.setup["brooder_slots"]:
			frappe.db.set_value("Warehouse", slot, "livestock_occupied_by", "T-Elsewhere")
		with self.assertRaises(frappe.ValidationError) as ctx:
			frappe.get_doc(
				{
					"doctype": "Purchase Receipt",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"items": [{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}],
				}
			).insert(ignore_permissions=True)
		self.assertIn("T-Brooder", str(ctx.exception))

	def test_return_of_growing_batch_chicks_refused(self):
		# a return would leave the stage-1 Work Order expecting the returned chicks: deaths on arrival
		# are mortality, so the stage's loss still equals its logged deaths
		pr = receive_chicks(500, "2026-12-01")
		ret = make_return_doc("Purchase Receipt", pr)
		ret.posting_date = "2026-12-01"
		ret.set_posting_time = 1
		ret.items[0].qty = -10
		ret.items[0].received_qty = -10
		ret.insert(ignore_permissions=True)
		with self.assertRaisesRegex(frappe.ValidationError, "as mortality on the batch instead of a return"):
			ret.submit()
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Growing")

	def test_receipt_recorded_on_project(self):
		pr = receive_chicks(500, "2026-12-01")
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_receipt"), pr)

	def test_cancel_other_receipt_into_batch_keeps_batch(self):
		receive_chicks(500, "2026-12-01")
		top_up = frappe.get_doc(
			{
				"doctype": "Purchase Receipt",
				"company": self.setup["company"],
				"supplier": self.setup["supplier"],
				"posting_date": "2026-12-01",
				"set_posting_time": 1,
				"items": [
					{
						"item_code": "T-Day-Old Chick",
						"qty": 20,
						"rate": 1,
						"project": CODE,
						"warehouse": self.a,
						"use_serial_batch_fields": 1,
						"batch_no": f"{CODE}-DOC",
					}
				],
			}
		)
		top_up.insert(ignore_permissions=True)
		top_up.submit()
		top_up.cancel()
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Growing")
		self.assertEqual(
			[(w.production_item, w.docstatus) for w in self._work_orders(CODE)],
			[("T-Broiler Grower", 1), ("T-Broiler", 0)],
		)
		self.assertEqual(frappe.db.get_value("Warehouse", self.a, "livestock_occupied_by"), CODE)

	def test_amend_cancelled_receipt_places_new_batch(self):
		pr = frappe.get_doc("Purchase Receipt", receive_chicks(500, "2026-12-01"))
		pr.cancel()

		amended = frappe.copy_doc(pr)
		amended.amended_from = pr.name
		amended.docstatus = 0
		amended.insert(ignore_permissions=True)
		amended.submit()

		new = f"{CODE}-2"
		self.assertEqual(amended.items[0].project, new)
		self.assertEqual(amended.items[0].batch_no, f"{new}-DOC")
		self.assertEqual(frappe.db.get_value("Project", new, "livestock_status"), "Growing")
		self.assertEqual(
			frappe.db.get_value("Warehouse", amended.items[0].warehouse, "livestock_occupied_by"), new
		)
		self.assertEqual(
			[(w.production_item, w.docstatus) for w in self._work_orders(new)],
			[("T-Broiler Grower", 1), ("T-Broiler", 0)],
		)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Cancelled")

	def test_zero_quantity_stocking_row_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			receive_chicks(0, "2026-12-01")
		self.assertFalse(frappe.db.exists("Project", CODE))
