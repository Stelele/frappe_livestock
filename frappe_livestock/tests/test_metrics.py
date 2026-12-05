from unittest import mock

import frappe
from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import make_closing_entry_from_opening
from erpnext.accounts.doctype.pos_invoice.test_pos_invoice import create_pos_invoice
from erpnext.accounts.doctype.pos_opening_entry.test_pos_opening_entry import create_opening_entry
from erpnext.accounts.doctype.pos_profile.test_pos_profile import make_pos_profile
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import change_settings, freeze_time

from frappe_livestock.livestock import housing, selling, stage_change
from frappe_livestock.livestock.metrics import batch_metrics, cost_as_of, daily_flows, period_flows
from frappe_livestock.tests.factories import _ensure, _item, make_broiler_setup, receive_chicks

CODE = "T-BRL-2026-12-01"


class TestMetrics(ERPNextTestSuite):
	def setUp(self):
		# Frappe caches each doctype's new-doc defaults per process, today's date included: a document
		# built under one frozen date would hand that date to the next test's mapped invoice
		frappe.local.new_doc_templates.clear()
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

	def test_metrics_as_of_past_date(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		self._buy_feed("2026-12-10")
		self._card_deaths(3, "2026-12-03")
		self._confirm("2026-12-29")
		self._confirm("2027-01-19")
		with freeze_time("2027-01-22 12:00:00"):
			selling.log_selling_mortality(CODE, 2, "2027-01-22", "heat")
		self._sell(100)

		# a past date is rebuilt; today (or later) is the live view
		with freeze_time("2027-01-23 12:00:00"):
			m = batch_metrics(CODE, "2027-01-21")
			before = batch_metrics(CODE, "2026-12-02")
			grow = batch_metrics(CODE, "2027-01-01")
			now = batch_metrics(CODE, "2027-01-23")

		# the sale and the selling death of the 22nd come after: only the card deaths count
		self.assertEqual((m["sold"], m["revenue"], m["deaths"], m["alive"]), (0, 0, 3, 497))
		self.assertEqual(m["cost_to_date"], 700)
		self.assertEqual((m["status"], m["stage"], m["stage_label"]), ("Selling", "Selling", "Selling"))
		self.assertEqual(m["location"], self.setup["selling_warehouse"])
		self.assertIsNone(m["ended_on"])

		# no deaths yet, no feed yet, still in its first stage in the brooder
		self.assertEqual((before["deaths"], before["alive"], before["cost_to_date"]), (0, 500, 500))
		self.assertEqual((before["status"], before["stage"]), ("Growing", "T-Broiler Grower"))
		self.assertIn(before["location"], self.setup["brooder_slots"])

		self.assertEqual((grow["status"], grow["stage"]), ("Growing", "T-Broiler"))
		self.assertIn(grow["location"], self.setup["grow_slots"])

		self.assertEqual((now["sold"], now["deaths"], now["alive"]), (100, 5, 395))

	def test_today_counts_future_dated_invoices(self):
		"""Today's figures are the desk's: an invoice dated ahead still counts, as it always did."""
		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-03 12:00:00"):
			self._direct_invoice("2027-02-01", qty=10, rate=20)
			self.assertEqual(batch_metrics(CODE, "2026-12-03")["cost_to_date"], 700)
			self.assertEqual(batch_metrics(CODE)["cost_to_date"], 700)
		with freeze_time("2026-12-05 12:00:00"):
			# a past date leaves it out
			self.assertEqual(batch_metrics(CODE, "2026-12-03")["cost_to_date"], 500)

	def _direct_invoice(self, on, qty, rate):
		invoice = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"company": self.setup["company"],
				"supplier": self.setup["supplier"],
				"posting_date": on,
				"set_posting_time": 1,
				"due_date": on,
				"items": [{"item_code": "T-Feed", "qty": qty, "rate": rate, "project": CODE}],
			}
		)
		invoice.insert(ignore_permissions=True)
		invoice.submit()
		return invoice

	def test_order_level_invoice_as_of(self):
		"""Receipts of one order line, billed from the order: each date sees only what was received
		and billed by then."""
		from erpnext.buying.doctype.purchase_order.purchase_order import (
			make_purchase_invoice,
			make_purchase_receipt,
		)

		receive_chicks(500, "2026-12-01", rate=1.0)

		def dated(doc, on):
			doc.set_posting_time = 1
			doc.posting_date = on
			if doc.doctype == "Purchase Invoice":
				doc.due_date = on
			return doc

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
		for on, qty in (("2026-12-10", 6), ("2026-12-12", 4)):
			with freeze_time(f"{on} 12:00:00"):
				pr = dated(make_purchase_receipt(po.name), on)
				pr.items[0].qty = qty
				pr.items[0].project = CODE
				pr.insert()
				pr.submit()
			if on == "2026-12-10":
				with freeze_time("2026-12-11 12:00:00"):
					pi = dated(make_purchase_invoice(po.name), "2026-12-11")
					pi.items[0].qty = 6
					pi.items[0].project = CODE
					pi.items[0].pr_detail = None
					pi.items[0].purchase_receipt = None
					pi.insert()
					pi.submit()

		# the 6 received, not yet billed
		self.assertEqual(cost_as_of([CODE], "2026-12-10"), {CODE: 620})
		# billed 6 of the 6 received so far: the later receipt doesn't dilute the bill yet
		self.assertEqual(cost_as_of([CODE], "2026-12-11"), {CODE: 620})
		# 6 billed (120) + 4 of 10 received still unbilled (80)
		self.assertEqual(cost_as_of([CODE], "2026-12-12"), {CODE: 700})

	def test_cost_counts_receipt_then_invoice_difference_on_invoice_date(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-02 12:00:00"):
			receipt = frappe.get_doc(
				{
					"doctype": "Purchase Receipt",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"posting_date": "2026-12-02",
					"set_posting_time": 1,
					"items": [{"item_code": "T-Feed", "qty": 10, "rate": 10, "project": CODE}],
				}
			)
			receipt.insert(ignore_permissions=True)
			receipt.submit()
		# the supplier bills more than the receipt said
		with (
			change_settings("Accounts Settings", over_billing_allowance=50),
			freeze_time("2026-12-06 12:00:00"),
		):
			invoice = frappe.get_doc(
				{
					"doctype": "Purchase Invoice",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"posting_date": "2026-12-06",
					"set_posting_time": 1,
					"items": [
						{
							"item_code": "T-Feed",
							"qty": 10,
							"rate": 12,
							"project": CODE,
							"purchase_receipt": receipt.name,
							"pr_detail": receipt.items[0].name,
							"warehouse": receipt.items[0].warehouse,
						}
					],
				}
			)
			invoice.insert(ignore_permissions=True)
			invoice.submit()

		# the chicks (500) count from placement; the feed at 100 from its receipt, at 120 once invoiced
		self.assertEqual(cost_as_of([CODE], "2026-12-01"), {CODE: 500})
		self.assertEqual(cost_as_of([CODE], "2026-12-04"), {CODE: 600})
		self.assertEqual(cost_as_of([CODE], "2026-12-06"), {CODE: 620})
		self.assertEqual(batch_metrics(CODE)["cost_to_date"], 620)

	def _foreign_payable(self) -> tuple[str, str]:
		"""(currency, payable account) in a currency other than the company's."""
		company = self.setup["company"]
		company_currency = frappe.get_cached_value("Company", company, "default_currency")
		currency = "EUR" if company_currency == "USD" else "USD"
		account = frappe.db.get_value(
			"Account",
			{"company": company, "account_type": "Payable", "is_group": 0, "account_currency": currency},
		)
		if not account:
			creditors = frappe.get_cached_value("Company", company, "default_payable_account")
			account = (
				frappe.get_doc(
					{
						"doctype": "Account",
						"account_name": f"T-Payable {currency}",
						"company": company,
						"parent_account": frappe.db.get_value("Account", creditors, "parent_account"),
						"account_type": "Payable",
						"account_currency": currency,
					}
				)
				.insert(ignore_permissions=True)
				.name
			)
		return currency, account

	def test_foreign_currency_counts_in_company_currency(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		currency, payable = self._foreign_payable()
		with freeze_time("2026-12-02 12:00:00"):
			invoice = frappe.get_doc(
				{
					"doctype": "Purchase Invoice",
					"company": self.setup["company"],
					# a supplier of its own: a party keeps one billing currency
					"supplier": _ensure(
						"Supplier",
						f"T-Supplier {currency}",
						supplier_name=f"T-Supplier {currency}",
						supplier_group="T-Supplier Group",
					),
					"posting_date": "2026-12-02",
					"set_posting_time": 1,
					"currency": currency,
					"conversion_rate": 2,
					"credit_to": payable,
					"items": [{"item_code": "T-Feed", "qty": 10, "rate": 5, "project": CODE}],
				}
			)
			invoice.insert(ignore_permissions=True)
			invoice.submit()

		self.assertEqual((invoice.net_total, invoice.base_net_total), (50, 100))
		self.assertEqual(cost_as_of([CODE], "2026-12-02"), {CODE: 600})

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

	def test_period_flows_split_by_date(self):
		self._to_selling()  # 3 card deaths on 2026-12-03
		self._buy_feed("2026-12-10")
		self._sell(100)  # 2027-01-22

		first = period_flows([CODE], "2026-12-01", "2026-12-10")[CODE]
		later = period_flows([CODE], "2026-12-05", "2027-01-31")[CODE]
		none = period_flows([CODE], "2026-11-01", "2026-11-30")[CODE]

		self.assertEqual(first, {"deaths": 3, "sold": 0, "revenue": 0, "inputs_bought": 200})
		self.assertEqual(later, {"deaths": 0, "sold": 100, "revenue": 500, "inputs_bought": 200})
		self.assertEqual(none, {"deaths": 0, "sold": 0, "revenue": 0, "inputs_bought": 0})
		days = daily_flows([CODE], "2026-12-01", "2027-01-31")[CODE]
		self.assertEqual(sorted(days), ["2026-12-03", "2026-12-10", "2027-01-22"])
		self.assertEqual(days["2026-12-10"], {"deaths": 0, "sold": 0, "revenue": 0, "inputs_bought": 200})

	def test_period_inputs_add_up_to_cost(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		feed = self._buy_feed("2026-12-10")
		self._buy_feed("2027-01-05")
		# the first feed is billed at a different amount a month later
		with (
			change_settings("Accounts Settings", over_billing_allowance=50),
			freeze_time("2027-01-12 12:00:00"),
		):
			bill = frappe.get_doc(
				{
					"doctype": "Purchase Invoice",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"posting_date": "2027-01-12",
					"set_posting_time": 1,
					"due_date": "2027-01-12",
					"items": [
						{
							"item_code": "T-Feed",
							"qty": 10,
							"rate": 25,
							"project": CODE,
							"purchase_receipt": feed.name,
							"pr_detail": feed.items[0].name,
							"warehouse": feed.items[0].warehouse,
						}
					],
				}
			)
			bill.insert(ignore_permissions=True)
			bill.submit()

		december = period_flows([CODE], "2026-12-01", "2026-12-31")[CODE]["inputs_bought"]
		january = period_flows([CODE], "2027-01-01", "2027-01-31")[CODE]["inputs_bought"]

		self.assertEqual((december, january), (200, 200 + 50))
		self.assertEqual(december + january + 500, batch_metrics(CODE)["cost_to_date"])

	def test_flow_query_count_does_not_grow_with_batches(self):
		codes = []
		for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
			receive_chicks(100, day, rate=1.0)
			# free the slot so the next batch can be placed
			for slot in self.setup["brooder_slots"]:
				frappe.db.set_value("Warehouse", slot, "livestock_occupied_by", None)
			codes.append(f"T-BRL-{day}")
		for code in codes:
			with freeze_time("2026-12-10 12:00:00"):
				frappe.get_doc(
					{
						"doctype": "Purchase Receipt",
						"company": self.setup["company"],
						"supplier": self.setup["supplier"],
						"posting_date": "2026-12-10",
						"set_posting_time": 1,
						"items": [{"item_code": "T-Feed", "qty": 1, "rate": 20, "project": code}],
					}
				).insert(ignore_permissions=True).submit()

		def queries(projects, to_date="2026-12-30"):
			with mock.patch.object(frappe.db, "sql", wraps=frappe.db.sql) as spy:
				daily_flows(projects, "2026-12-01", to_date)
			return spy.call_count

		queries(codes)  # warm the template cache
		self.assertEqual(queries(codes[:1]), queries(codes))
		self.assertEqual(queries(codes, "2026-12-01"), queries(codes))
		self.assertGreater(len(daily_flows(codes, "2026-12-01", "2026-12-30")[codes[2]]), 0)

	def test_period_inputs_of_an_order_line_shared_by_receipts(self):
		"""Two receipts of one order line, billed from the order (po_detail): inputs follow cost_as_of."""
		from erpnext.buying.doctype.purchase_order.purchase_order import (
			make_purchase_invoice,
			make_purchase_receipt,
		)

		receive_chicks(500, "2026-12-01", rate=1.0)

		def dated(doc, on):
			doc.set_posting_time = 1
			doc.posting_date = on
			if doc.doctype == "Purchase Invoice":
				doc.due_date = on
			return doc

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
		for on, qty in (("2026-12-10", 6), ("2026-12-12", 4)):
			with freeze_time(f"{on} 12:00:00"):
				pr = dated(make_purchase_receipt(po.name), on)
				pr.items[0].qty = qty
				pr.items[0].project = CODE
				pr.insert()
				pr.submit()
			if on == "2026-12-10":
				with freeze_time("2026-12-11 12:00:00"):
					pi = dated(make_purchase_invoice(po.name), "2026-12-11")
					pi.items[0].qty = 6
					pi.items[0].project = CODE
					pi.items[0].pr_detail = None
					pi.items[0].purchase_receipt = None
					pi.insert()
					pi.submit()

		days = daily_flows([CODE], "2026-12-01", "2026-12-31")[CODE]

		# the 6 received (120); billing them moves nothing; the 4 received later add 80
		self.assertEqual(
			{d: v["inputs_bought"] for d, v in days.items()}, {"2026-12-10": 120, "2026-12-12": 80}
		)
		self.assertEqual(period_flows([CODE], "2026-12-11", "2026-12-12")[CODE]["inputs_bought"], 80)
		self.assertEqual(
			period_flows([CODE], "2026-12-01", "2026-12-31")[CODE]["inputs_bought"] + 500,
			cost_as_of([CODE], None)[CODE],
		)

	def test_period_inputs_of_a_partly_billed_receipt(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		receipt = self._buy_feed("2026-12-10")  # 10 at 20
		with (
			change_settings("Accounts Settings", over_billing_allowance=50),
			freeze_time("2026-12-15 12:00:00"),
		):
			bill = frappe.get_doc(
				{
					"doctype": "Purchase Invoice",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"posting_date": "2026-12-15",
					"set_posting_time": 1,
					"due_date": "2026-12-15",
					"items": [
						{
							"item_code": "T-Feed",
							"qty": 4,
							"rate": 30,
							"project": CODE,
							"purchase_receipt": receipt.name,
							"pr_detail": receipt.items[0].name,
							"warehouse": receipt.items[0].warehouse,
						}
					],
				}
			)
			bill.insert(ignore_permissions=True)
			bill.submit()

		days = daily_flows([CODE], "2026-12-01", "2026-12-31")[CODE]

		# 4 billed at 30 (120) and the 6 unbilled stay at 20 (120): 40 more than the receipt said
		self.assertEqual(
			{d: v["inputs_bought"] for d, v in days.items()}, {"2026-12-10": 200, "2026-12-15": 40}
		)
		self.assertEqual(cost_as_of([CODE], "2026-12-15")[CODE], 740)

	def test_service_bill_without_item_counts_in_cost_not_inputs(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-05 12:00:00"):
			company = self.setup["company"]
			bill = frappe.get_doc(
				{
					"doctype": "Purchase Invoice",
					"company": company,
					"supplier": self.setup["supplier"],
					"posting_date": "2026-12-05",
					"set_posting_time": 1,
					"due_date": "2026-12-05",
					"items": [
						{
							"item_name": "Vet visit",
							"description": "Vet visit",
							"qty": 1,
							"rate": 70,
							"project": CODE,
							"expense_account": frappe.db.get_value(
								"Company", company, "default_expense_account"
							)
							or frappe.db.get_value(
								"Account", {"company": company, "root_type": "Expense", "is_group": 0}
							),
						}
					],
				}
			)
			bill.insert(ignore_permissions=True)
			bill.submit()

		self.assertEqual(cost_as_of([CODE], "2026-12-05")[CODE], 570)
		self.assertEqual(batch_metrics(CODE)["cost_to_date"], 570)
		self.assertEqual(period_flows([CODE], "2026-12-01", "2026-12-31")[CODE]["inputs_bought"], 0)

	def test_non_batch_name_is_skipped_and_dates_may_be_date_objects(self):
		from frappe.utils import getdate

		receive_chicks(500, "2026-12-01", rate=1.0)
		self._buy_feed("2026-12-10")

		flows = period_flows([CODE, "No Such Project"], getdate("2026-12-01"), getdate("2026-12-31"))

		self.assertEqual(list(flows), [CODE])
		self.assertEqual(flows[CODE]["inputs_bought"], 200)
		self.assertEqual(cost_as_of([CODE], getdate("2026-12-10"))[CODE], 700)
