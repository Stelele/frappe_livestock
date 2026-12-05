from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.stock.doctype.batch.batch import get_batch_qty
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time
from frappe.utils import flt, getdate

from frappe_livestock.livestock import housing, selling
from frappe_livestock.livestock.scheduler import daily
from frappe_livestock.patches import backfill_livestock_ended_on
from frappe_livestock.tests.factories import _item, make_broiler_setup, run_to_selling

CODE = "T-BRL-2026-12-01"
SECOND = "T-BRL-2026-12-02"
SALE_DAY = "2027-01-22"


class TestSelling(ERPNextTestSuite):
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
		self.shop = self.setup["selling_warehouse"]
		run_to_selling(495, "2026-12-01", "2026-12-29", "2027-01-19")

	def _sell(self, rows, on=SALE_DAY, doctype="Sales Invoice"):
		"""Submit an update-stock invoice of T-Broiler; rows = [(batch, qty)]."""
		with freeze_time(f"{on} 12:00:00"):
			si = create_sales_invoice(
				company=self.setup["company"],
				item_code="T-Broiler",
				qty=rows[0][1],
				warehouse=self.shop,
				update_stock=1,
				posting_date=on,
				use_serial_batch_fields=1,
				do_not_save=True,
			)
			si.items[0].batch_no = rows[0][0]
			for batch_no, qty in rows[1:]:
				extra = frappe.copy_doc(si.items[0])
				extra.update({"qty": qty, "batch_no": batch_no})
				si.append("items", extra)
			si.insert(ignore_permissions=True)
			si.submit()
		return si

	def _birds(self, project):
		return flt(get_batch_qty(batch_no=f"{project}-S2", warehouse=self.shop))

	def _buy_feed(self, project, qty, on, item_code="T-Feed"):
		with freeze_time(f"{on} 12:00:00"):
			receipt = frappe.get_doc(
				{
					"doctype": "Purchase Receipt",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"posting_date": on,
					"set_posting_time": 1,
					"items": [{"item_code": item_code, "qty": qty, "rate": 20, "project": project}],
				}
			)
			receipt.insert(ignore_permissions=True)
			receipt.submit()
		self.assertEqual(receipt.items[0].warehouse, self.shop)
		return receipt

	def _issues(self, project):
		return frappe.get_all(
			"Stock Entry",
			filters={"project": project, "purpose": "Material Issue", "docstatus": 1},
			pluck="name",
		)

	def test_pos_invoice_row_gets_project(self):
		si = self._sell([(f"{CODE}-S2", 10)])

		self.assertEqual(si.items[0].project, CODE)
		sle_project = frappe.db.get_value(
			"Stock Ledger Entry",
			{"voucher_no": si.name, "item_code": "T-Broiler", "is_cancelled": 0},
			"project",
		)
		self.assertEqual(sle_project, CODE)
		self.assertEqual(self._birds(CODE), 485)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Selling")

	def test_pos_invoice_stamp_on_unsaved_doc(self):
		pos = frappe.get_doc(
			{
				"doctype": "POS Invoice",
				"items": [
					{"item_code": "T-Broiler", "qty": 1, "batch_no": f"{CODE}-S2"},
					{"item_code": "T-Feed", "qty": 1},
				],
			}
		)
		selling.stamp_project(pos)
		self.assertEqual([row.project for row in pos.items], [CODE, None])

	def test_selling_mortality_material_issue(self):
		with freeze_time(f"{SALE_DAY} 12:00:00"):
			name = selling.log_selling_mortality(CODE, 2, SALE_DAY, "heat stress")
			entry = frappe.get_doc("Stock Entry", name)
			self.assertEqual((entry.docstatus, entry.purpose, entry.project), (1, "Material Issue", CODE))
			self.assertEqual(entry.remarks, "heat stress")
			(row,) = entry.items
			self.assertEqual(
				(row.item_code, row.qty, row.batch_no, row.s_warehouse, row.project),
				("T-Broiler", 2, f"{CODE}-S2", self.shop, CODE),
			)
			self.assertEqual(self._birds(CODE), 493)

			with self.assertRaises(frappe.ValidationError):
				selling.log_selling_mortality(CODE, 494, SALE_DAY, None)

	def test_feed_bought_while_selling_written_off_at_sell_out(self):
		self._buy_feed(CODE, 5, "2027-01-20")
		grow_slot = frappe.db.get_value("Warehouse", {"livestock_occupied_by": CODE}, "name")
		self.assertIn(grow_slot, self.setup["grow_slots"])
		self.assertEqual(
			selling.selling_input_balance(CODE), [{"item_code": "T-Feed", "batch_no": None, "qty": 5}]
		)

		si = self._sell([(f"{CODE}-S2", 495)])

		(issue,) = self._issues(CODE)
		entry = frappe.get_doc("Stock Entry", issue)
		self.assertEqual(
			[(r.item_code, r.qty, r.s_warehouse, r.project) for r in entry.items],
			[("T-Feed", 5, self.shop, CODE)],
		)
		self.assertEqual(str(entry.posting_date), SALE_DAY)
		self.assertEqual(selling.selling_input_balance(CODE), [])
		project = frappe.get_doc("Project", CODE)
		self.assertEqual((project.livestock_status, project.status), ("Completed", "Completed"))
		self.assertEqual(
			frappe.db.get_value(
				"Warehouse", grow_slot, ["livestock_occupied_by", "livestock_last_emptied_on"]
			),
			(None, frappe.utils.getdate(SALE_DAY)),
		)

		# idempotent: running the check again books nothing more
		selling.check_sell_out(si)
		selling.sell_out(CODE, SALE_DAY)
		self.assertEqual(self._issues(CODE), [issue])

	def test_two_batches_selling_fifo_attribution(self):
		run_to_selling(300, "2026-12-02", "2026-12-30", "2027-01-20")
		self._buy_feed(SECOND, 4, "2027-01-21")

		si = self._sell([(f"{CODE}-S2", 495), (f"{SECOND}-S2", 20)])

		self.assertEqual([row.project for row in si.items], [CODE, SECOND])
		sle = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_no": si.name, "is_cancelled": 0},
			fields=["project", "actual_qty"],
			order_by="actual_qty",
		)
		self.assertEqual([(r.project, r.actual_qty) for r in sle], [(CODE, -495), (SECOND, -20)])
		# only the sold-out batch completes; the other's feed stays put
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Completed")
		self.assertEqual(frappe.db.get_value("Project", SECOND, "livestock_status"), "Selling")
		self.assertEqual(self._issues(SECOND), [])
		self.assertEqual(
			selling.selling_input_balance(SECOND), [{"item_code": "T-Feed", "batch_no": None, "qty": 4}]
		)

	def test_unpicked_row_gets_fifo_batch_and_project(self):
		run_to_selling(300, "2026-12-02", "2026-12-30", "2027-01-20")

		si = self._sell([(None, 500)])

		self.assertEqual(
			[(row.batch_no, row.qty, row.project) for row in si.items],
			[(f"{CODE}-S2", 495, CODE), (f"{SECOND}-S2", 5, SECOND)],
		)
		self.assertEqual(si.total_qty, 500)
		self.assertAlmostEqual(si.grand_total, 500 * 100, places=2)
		sle = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_no": si.name, "is_cancelled": 0},
			fields=["project", "actual_qty"],
			order_by="actual_qty",
		)
		self.assertEqual([(r.project, r.actual_qty) for r in sle], [(CODE, -495), (SECOND, -5)])
		self.assertEqual(self._birds(CODE), 0)
		self.assertEqual(self._birds(SECOND), 295)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Completed")
		self.assertEqual(frappe.db.get_value("Project", SECOND, "livestock_status"), "Selling")

	def test_sale_beyond_birds_in_stock_refused_with_count(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Only 495 of T-Broiler"):
			self._sell([(None, 600)])

	def test_last_birds_dying_completes_batch(self):
		grow_slot = frappe.db.get_value("Warehouse", {"livestock_occupied_by": CODE}, "name")
		self._sell([(f"{CODE}-S2", 490)])
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Selling")

		with freeze_time(f"{SALE_DAY} 12:00:00"):
			selling.log_selling_mortality(CODE, 5, SALE_DAY, "disease")

		self.assertEqual(self._birds(CODE), 0)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Completed")
		self.assertFalse(frappe.db.get_value("Warehouse", grow_slot, "livestock_occupied_by"))

	def test_write_off_failure_keeps_invoice(self):
		self._buy_feed(CODE, 5, "2027-01-20")
		with patch.object(selling, "_issue", side_effect=frappe.ValidationError("boom")):
			si = self._sell([(f"{CODE}-S2", 495)])

		self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "docstatus"), 1)
		self.assertEqual(self._birds(CODE), 0)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Selling")
		self.assertTrue(frappe.db.exists("Error Log", {"method": f"Livestock sell-out failed for {CODE}"}))
		self.assertEqual(
			selling.selling_input_balance(CODE), [{"item_code": "T-Feed", "batch_no": None, "qty": 5}]
		)

	def test_batched_medicine_written_off_at_sell_out(self):
		item = _item("T-Batched Medicine", "T-Medicine Group", has_batch_no=1)
		receipt = self._buy_feed(CODE, 3, "2027-01-20", item_code=item)
		(batch_no,) = frappe.get_all(
			"Batch", filters={"item": item, "reference_name": receipt.name}, pluck="name"
		)
		self.assertEqual(
			selling.selling_input_balance(CODE), [{"item_code": item, "batch_no": batch_no, "qty": 3}]
		)

		self._sell([(f"{CODE}-S2", 495)])

		(issue,) = self._issues(CODE)
		entry = frappe.get_doc("Stock Entry", issue)
		(row,) = entry.items
		self.assertEqual((row.item_code, row.qty, row.batch_no, row.project), (item, 3, batch_no, CODE))
		self.assertEqual(flt(get_batch_qty(batch_no=batch_no, warehouse=self.shop)), 0)
		self.assertEqual(selling.selling_input_balance(CODE), [])
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Completed")

	def test_selling_mortality_issue_can_be_cancelled(self):
		with freeze_time(f"{SALE_DAY} 12:00:00"):
			name = selling.log_selling_mortality(CODE, 2, SALE_DAY, "found dead")
			entry = frappe.get_doc("Stock Entry", name)
			entry.cancel()
		self.assertEqual(frappe.db.get_value("Stock Entry", name, "docstatus"), 2)
		self.assertEqual(self._birds(CODE), 495)

	def test_daily_retries_failed_sell_out(self):
		self._buy_feed(CODE, 5, "2027-01-20")
		with patch.object(selling, "_issue", side_effect=frappe.ValidationError("boom")):
			self._sell([(f"{CODE}-S2", 495)])
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Selling")

		with freeze_time("2027-01-23 12:00:00"):
			daily("2027-01-23")

		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Completed")
		self.assertEqual(selling.selling_input_balance(CODE), [])

	def test_daily_leaves_batch_with_birds_selling(self):
		with freeze_time("2027-01-23 12:00:00"):
			daily("2027-01-23")
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Selling")

	def test_non_stock_invoice_gets_no_fifo_pick(self):
		with freeze_time(f"{SALE_DAY} 12:00:00"):
			si = create_sales_invoice(
				company=self.setup["company"],
				item_code="T-Broiler",
				qty=10,
				warehouse=self.shop,
				update_stock=0,
				posting_date=SALE_DAY,
				do_not_save=True,
			)
			si.insert(ignore_permissions=True)
		self.assertEqual(len(si.items), 1)
		self.assertFalse(si.items[0].batch_no)
		self.assertFalse(si.items[0].project)

	def test_retry_sell_out_only_when_selling_and_empty(self):
		self.assertFalse(selling.retry_sell_out(CODE, "2027-01-23"))
		self._buy_feed(CODE, 5, "2027-01-20")
		with patch.object(selling, "_issue", side_effect=frappe.ValidationError("boom")):
			self._sell([(f"{CODE}-S2", 495)])
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Selling")
		with freeze_time("2027-01-23 12:00:00"):
			self.assertTrue(selling.retry_sell_out(CODE, "2027-01-23"))
			self.assertFalse(selling.retry_sell_out(CODE, "2027-01-23"))

	def test_fifo_pre_count_resolves_bundle_rows(self):
		run_to_selling(300, "2026-12-02", "2026-12-30", "2027-01-20")
		with freeze_time(f"{SALE_DAY} 12:00:00"):
			si = create_sales_invoice(
				company=self.setup["company"],
				item_code="T-Broiler",
				qty=400,
				warehouse=self.shop,
				update_stock=1,
				posting_date=SALE_DAY,
				do_not_save=True,
			)
			si.items[0].batch_no = None
			rest = frappe.copy_doc(si.items[0])
			rest.update({"qty": 100, "stock_qty": 100, "batch_no": None})
			si.append("items", rest)
			# the first row's batch comes from a bundle, not from batch_no
			first = si.items[0]

			def row_batch(row):
				return f"{CODE}-S2" if row is first else row.get("batch_no")

			with patch.object(selling, "_row_batch", side_effect=row_batch):
				selling.stamp_project(si)
		picked = [(row.batch_no, row.qty) for row in si.items if row.batch_no]
		self.assertEqual(picked, [(f"{CODE}-S2", 95), (f"{SECOND}-S2", 5)])

	def test_sell_out_records_ended_on(self):
		self.assertFalse(frappe.db.get_value("Project", CODE, "livestock_ended_on"))
		self._sell([(f"{CODE}-S2", 495)])
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Completed")
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_ended_on"), getdate(SALE_DAY))

	def test_backfill_ended_on_uses_last_sale_or_death(self):
		self._sell([(f"{CODE}-S2", 495)])
		frappe.db.set_value("Project", CODE, "livestock_ended_on", None)
		backfill_livestock_ended_on.execute()
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_ended_on"), getdate(SALE_DAY))

	def test_template_without_stages_is_rejected(self):
		run_to_selling(300, "2026-12-02", "2026-12-30", "2027-01-20")
		tpl = frappe.get_doc("Livestock Template", frappe.db.get_value("Project", CODE, "livestock_template"))
		tpl.stages = []
		with patch.object(selling.frappe, "get_cached_doc", return_value=tpl):
			with self.assertRaises(frappe.ValidationError):
				selling._selling_context(CODE)
