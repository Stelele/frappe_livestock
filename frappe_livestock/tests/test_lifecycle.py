import json

import frappe
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.report.gross_profit.gross_profit import execute as gross_profit
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time
from frappe.utils import add_days, flt, getdate

from frappe_livestock.api import batch as batch_api
from frappe_livestock.livestock import housing
from frappe_livestock.livestock.metrics import batch_metrics
from frappe_livestock.livestock.scheduler import daily
from frappe_livestock.tests.factories import make_broiler_setup, receive_chicks

CODE = "T-BRL-2026-12-01"
CHICK_RATE = 1.0
FEED_RATE = 20
SALE_RATE = 10


class TestLifecycle(ERPNextTestSuite):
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

	def _buy_feed(self, qty, on):
		with freeze_time(f"{on} 12:00:00"):
			receipt = frappe.get_doc(
				{
					"doctype": "Purchase Receipt",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"posting_date": on,
					"set_posting_time": 1,
					"items": [{"item_code": "T-Feed", "qty": qty, "rate": FEED_RATE, "project": CODE}],
				}
			)
			receipt.insert(ignore_permissions=True)
			receipt.submit()
		return qty * FEED_RATE

	def _deaths(self, qty, on):
		with freeze_time(f"{on} 12:00:00"):
			batch_api.log_mortality(CODE, qty, "test", on)

	def _days(self, start, end):
		day = getdate(start)
		while day <= getdate(end):
			with freeze_time(f"{day} 12:00:00"):
				daily(str(day))
			day = add_days(day, 1)

	def _confirm(self, on):
		with freeze_time(f"{on} 12:00:00"):
			return batch_api.confirm_stage_change(CODE, on)

	def _sell(self, qty, on):
		with freeze_time(f"{on} 12:00:00"):
			si = create_sales_invoice(
				company=self.setup["company"],
				item_code="T-Broiler",
				qty=qty,
				rate=SALE_RATE,
				warehouse=self.setup["selling_warehouse"],
				update_stock=1,
				posting_date=on,
				use_serial_batch_fields=1,
				do_not_save=True,
			)
			si.items[0].batch_no = f"{CODE}-S2"
			si.insert(ignore_permissions=True)
			si.submit()
		return si

	def test_full_broiler_batch(self):
		receive_chicks(500, "2026-12-01", rate=CHICK_RATE)
		purchases = 500 * CHICK_RATE
		brooder = frappe.db.get_value("Project", CODE, "livestock_slot")
		self.assertIn(brooder, self.setup["brooder_slots"])

		# brooding: weeks 1-4
		purchases += self._buy_feed(10, "2026-12-03")
		self._deaths(3, "2026-12-03")
		purchases += self._buy_feed(10, "2026-12-17")
		self._deaths(2, "2026-12-16")
		self._days("2026-12-02", "2026-12-28")
		self._confirm("2026-12-29")
		grow = frappe.db.get_value("Project", CODE, "livestock_slot")
		self.assertIn(grow, self.setup["grow_slots"])

		# growing: weeks 5-7
		purchases += self._buy_feed(15, "2027-01-05")
		self._deaths(1, "2027-01-08")
		self._days("2026-12-29", "2027-01-18")
		self._confirm("2027-01-19")
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Selling")

		# selling: feed bought now is written off when the last bird goes
		purchases += self._buy_feed(2, "2027-01-20")
		invoices = [self._sell(300, "2027-01-22"), self._sell(194, "2027-01-23")]

		project = frappe.get_doc("Project", CODE)
		self.assertEqual((project.livestock_status, project.status), ("Completed", "Completed"))
		for slot in (brooder, grow):
			self.assertFalse(frappe.db.get_value("Warehouse", slot, "livestock_occupied_by"))

		cards = frappe.get_all(
			"Job Card", filters={"project": CODE, "livestock_week": [">", 0]}, fields=["docstatus"]
		)
		self.assertEqual(sorted(c.docstatus for c in cards), [1] * 7)

		loss = frappe.get_all(
			"Work Order", filters={"project": CODE, "docstatus": 1}, pluck="process_loss_qty"
		)
		self.assertEqual(len(loss), 2)
		self.assertEqual(sum(flt(q) for q in loss), 6)

		_columns, data = gross_profit(
			frappe._dict(
				company=self.setup["company"],
				from_date="2027-01-22",
				to_date="2027-01-23",
				group_by="Invoice",
				project=json.dumps([CODE]),
			)
		)
		by_invoice = {row.get("sales_invoice"): row for row in data if row.get("indent") == 0}
		for si in invoices:
			self.assertIn(si.name, by_invoice)
			self.assertGreater(flt(by_invoice[si.name]["buying_amount"]), 0)

		m = batch_metrics(CODE, "2027-01-23")
		self.assertEqual((m["placed"], m["deaths"], m["sold"], m["alive"]), (500, 6, 494, 0))
		self.assertEqual(m["revenue"], 494 * SALE_RATE)
		self.assertEqual(m["cost_to_date"], purchases)
		self.assertEqual(m["profit"], m["revenue"] - purchases)
