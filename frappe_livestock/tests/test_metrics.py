import frappe
from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import make_closing_entry_from_opening
from erpnext.accounts.doctype.pos_invoice.test_pos_invoice import create_pos_invoice
from erpnext.accounts.doctype.pos_opening_entry.test_pos_opening_entry import create_opening_entry
from erpnext.accounts.doctype.pos_profile.test_pos_profile import make_pos_profile
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.livestock import housing, selling, stage_change
from frappe_livestock.livestock.metrics import batch_metrics
from frappe_livestock.tests.factories import _item, make_broiler_setup, receive_chicks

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
		# Sold birds keep their share of the cost; dead ones spread theirs over the rest.
		self.assertEqual(m["cost_per_bird"], round(700 / (395 + 100), 2))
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

	def test_order_invoiced_receipt_is_not_double_counted(self):
		"""PO -> receipt and PO -> invoice (not via the receipt): the feed is counted once."""
		from erpnext.buying.doctype.purchase_order.purchase_order import (
			make_purchase_invoice,
			make_purchase_receipt,
		)

		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-10 12:00:00"):
			po = frappe.get_doc(
				{
					"doctype": "Purchase Order",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"transaction_date": "2026-12-10",
					"schedule_date": "2026-12-10",
					"items": [
						{
							"item_code": "T-Feed",
							"qty": 10,
							"rate": 20,
							"project": CODE,
							"schedule_date": "2026-12-10",
							"warehouse": self.setup["brooder_slots"][0],
						}
					],
				}
			)
			po.insert()
			po.submit()
			pr = make_purchase_receipt(po.name)
			pr.items[0].project = CODE
			pr.insert()
			pr.submit()
			pi = make_purchase_invoice(po.name)
			pi.items[0].project = CODE
			pi.items[0].pr_detail = None
			pi.items[0].purchase_receipt = None
			pi.insert()
			pi.submit()
		self.assertEqual(batch_metrics(CODE)["cost_to_date"], 700)

	def test_order_line_received_twice_partly_invoiced(self):
		"""An order line received in two receipts and half invoiced from the order: the rest stays a cost."""
		from erpnext.buying.doctype.purchase_order.purchase_order import (
			make_purchase_invoice,
			make_purchase_receipt,
		)

		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-10 12:00:00"):
			po = frappe.get_doc(
				{
					"doctype": "Purchase Order",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"transaction_date": "2026-12-10",
					"schedule_date": "2026-12-10",
					"items": [
						{
							"item_code": "T-Feed",
							"qty": 10,
							"rate": 20,
							"project": CODE,
							"schedule_date": "2026-12-10",
							"warehouse": self.setup["brooder_slots"][0],
						}
					],
				}
			)
			po.insert()
			po.submit()
			for qty in (6, 4):
				pr = make_purchase_receipt(po.name)
				pr.items[0].qty = qty
				pr.items[0].project = CODE
				pr.insert()
				pr.submit()
			pi = make_purchase_invoice(po.name)
			pi.items[0].qty = 6
			pi.items[0].project = CODE
			pi.items[0].pr_detail = None
			pi.items[0].purchase_receipt = None
			pi.insert()
			pi.submit()
		# 6 invoiced (120) + 4 received, not yet invoiced (80) + chicks (500)
		self.assertEqual(batch_metrics(CODE)["cost_to_date"], 700)

	def test_direct_invoice_does_not_bill_an_unrelated_receipt(self):
		"""An invoice row with no order or receipt link bills nothing it was not raised from."""
		receive_chicks(500, "2026-12-01", rate=1.0)
		self._buy_feed("2026-12-10")
		_item("T-Office Supplies")
		with freeze_time("2026-12-11 12:00:00"):
			pi = frappe.get_doc(
				{
					"doctype": "Purchase Invoice",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"posting_date": "2026-12-11",
					"set_posting_time": 1,
					"items": [
						{
							"item_code": "T-Office Supplies",
							"qty": 10,
							"rate": 20,
							"po_detail": "",
							"pr_detail": "",
						}
					],
				}
			)
			pi.insert(ignore_permissions=True)
			pi.submit()
		self.assertEqual(batch_metrics(CODE)["cost_to_date"], 700)

	def _to_selling(self, qty=500, deaths=3):
		receive_chicks(qty, "2026-12-01", rate=1.0)
		self._card_deaths(deaths, "2026-12-03")
		self._confirm("2026-12-29")
		self._confirm("2027-01-19")

	def _sell(self, qty, rate=5, on="2027-01-22"):
		with freeze_time(f"{on} 12:00:00"):
			si = create_sales_invoice(
				company=self.setup["company"],
				item_code="T-Broiler",
				qty=qty,
				rate=rate,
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

	def test_sell_out_write_off_is_not_a_death(self):
		self._to_selling()
		with freeze_time("2027-01-20 12:00:00"):
			receipt = frappe.get_doc(
				{
					"doctype": "Purchase Receipt",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"posting_date": "2027-01-20",
					"set_posting_time": 1,
					"items": [{"item_code": "T-Feed", "qty": 5, "rate": 20, "project": CODE}],
				}
			)
			receipt.insert(ignore_permissions=True)
			receipt.submit()
		with freeze_time("2027-01-22 12:00:00"):
			selling.log_selling_mortality(CODE, 1, "2027-01-22", "heat")
		self._sell(496)

		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_status"), "Completed")
		# the sell-out wrote the feed off as a Material Issue against the batch
		issues = frappe.get_all(
			"Stock Entry",
			filters={"project": CODE, "purpose": "Material Issue", "docstatus": 1},
			pluck="name",
		)
		self.assertEqual(len(issues), 2)

		m = batch_metrics(CODE, "2027-01-22")

		self.assertEqual(m["deaths"], 4)
		self.assertEqual(m["sold"], 496)
		self.assertEqual(m["alive"], 0)
		self.assertEqual(m["cost_to_date"], 600)
		self.assertEqual(m["revenue"], 2480)

	def test_cancelled_sale_not_counted(self):
		self._to_selling()
		self._sell(100)
		extra = self._sell(10, rate=7, on="2027-01-23")
		with freeze_time("2027-01-23 13:00:00"):
			extra.cancel()

		m = batch_metrics(CODE)

		self.assertEqual((m["sold"], m["revenue"]), (100, 500))
		self.assertEqual(m["alive"], 500 - 3 - 100)

	def test_consolidated_pos_revenue_counted_once(self):
		self._to_selling()
		shop = self.setup["selling_warehouse"]
		frappe.db.set_single_value("POS Settings", "invoice_type", "POS Invoice")
		profile = make_pos_profile(company=self.setup["company"], warehouse=shop, name="T-POS")
		profile.reload()
		with freeze_time("2027-01-22 09:00:00"):
			opening = create_opening_entry(profile, frappe.session.user, get_obj=True)
		with freeze_time("2027-01-22 12:00:00"):
			pos = create_pos_invoice(
				company=self.setup["company"],
				pos_profile=profile.name,
				item_code="T-Broiler",
				qty=10,
				rate=5,
				warehouse=shop,
				posting_date="2027-01-22",
				use_serial_batch_fields=1,
				batch_no=f"{CODE}-S2",
				do_not_submit=1,
			)
			pos.append("payments", {"mode_of_payment": "Cash", "amount": 50})
			pos.save()
			pos.submit()
		self.assertEqual(pos.items[0].project, CODE)

		before = batch_metrics(CODE)
		self.assertEqual((before["sold"], before["revenue"]), (10, 50))

		with freeze_time("2027-01-22 13:00:00"):
			make_closing_entry_from_opening(opening).insert().submit()

		pos.reload()
		self.assertEqual(pos.status, "Consolidated")
		merged = frappe.get_doc("Sales Invoice", pos.consolidated_invoice)
		self.assertEqual([row.project for row in merged.items], [CODE])
		after = batch_metrics(CODE)
		self.assertEqual((after["sold"], after["revenue"]), (10, 50))
