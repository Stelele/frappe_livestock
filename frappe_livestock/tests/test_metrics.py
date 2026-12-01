import frappe
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.livestock import housing, selling, stage_change
from frappe_livestock.livestock.metrics import batch_metrics
from frappe_livestock.tests.factories import make_broiler_setup, receive_chicks

CODE = "T-BRL-2026-12-01"


class TestMetrics(ERPNextTestSuite):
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

	def _buy_feed(self, on, invoice_of=None):
		with freeze_time(f"{on} 12:00:00"):
			if invoice_of:
				doc = frappe.get_doc(
					{
						"doctype": "Purchase Invoice",
						"company": self.setup["company"],
						"supplier": self.setup["supplier"],
						"posting_date": on,
						"set_posting_time": 1,
						"items": [
							{
								"item_code": "T-Feed",
								"qty": 10,
								"rate": 20,
								"project": CODE,
								"purchase_receipt": invoice_of.name,
								"pr_detail": invoice_of.items[0].name,
								"warehouse": invoice_of.items[0].warehouse,
							}
						],
					}
				)
			else:
				doc = frappe.get_doc(
					{
						"doctype": "Purchase Receipt",
						"company": self.setup["company"],
						"supplier": self.setup["supplier"],
						"posting_date": on,
						"set_posting_time": 1,
						"items": [{"item_code": "T-Feed", "qty": 10, "rate": 20, "project": CODE}],
					}
				)
			doc.insert(ignore_permissions=True)
			doc.submit()
		return doc

	def _card_deaths(self, qty, on):
		name = frappe.db.get_value("Job Card", {"project": CODE, "livestock_week": 1}, "name")
		card = frappe.get_doc("Job Card", name)
		card.append("livestock_mortality", {"date": on, "qty": qty, "reason": "test"})
		card.save(ignore_permissions=True)

	def _confirm(self, on):
		with freeze_time(f"{on} 12:00:00"):
			stage_change.confirm(CODE, on)

	def test_metrics_full_cycle_numbers(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		self._buy_feed("2026-12-10")
		self._card_deaths(3, "2026-12-03")
		self._confirm("2026-12-29")
		self._confirm("2027-01-19")
		with freeze_time("2027-01-22 12:00:00"):
			selling.log_selling_mortality(CODE, 2, "2027-01-22", "heat")
			si = create_sales_invoice(
				company=self.setup["company"],
				item_code="T-Broiler",
				qty=100,
				rate=5,
				warehouse=self.setup["selling_warehouse"],
				update_stock=1,
				posting_date="2027-01-22",
				use_serial_batch_fields=1,
				do_not_save=True,
			)
			si.items[0].batch_no = f"{CODE}-S2"
			si.insert(ignore_permissions=True)
			si.submit()

		m = batch_metrics(CODE, "2027-01-22")

		self.assertEqual(m["cost_to_date"], 700)
		self.assertEqual(m["placed"], 500)
		self.assertEqual(m["deaths"], 5)
		self.assertEqual(m["sold"], 100)
		self.assertEqual(m["alive"], 395)
		self.assertEqual(m["revenue"], 500)
		self.assertEqual(m["profit"], -200)
		self.assertEqual(m["cost_per_bird"], round(700 / 395, 2))
		self.assertEqual(m["est_mortality_loss"], round(5 * 700 / 500, 2))
		self.assertEqual((m["code"], m["status"], m["stage_label"]), (CODE, "Selling", "Selling"))
		self.assertEqual(m["age_days"], 52)
		self.assertEqual(m["week"], 8)
		self.assertEqual(m["location"], self.setup["selling_warehouse"])

	def test_receipt_later_invoiced_is_not_double_counted(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		receipt = self._buy_feed("2026-12-10")
		self.assertEqual(batch_metrics(CODE)["cost_to_date"], 700)

		self._buy_feed("2026-12-11", invoice_of=receipt)

		m = batch_metrics(CODE)
		self.assertEqual(m["cost_to_date"], 700)
		self.assertEqual((m["stage_label"], m["deaths"], m["alive"]), ("T-Broiler Grower", 0, 500))
