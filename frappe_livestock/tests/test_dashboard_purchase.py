from unittest import mock

import frappe
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.api import batch as batch_api
from frappe_livestock.api import purchase
from frappe_livestock.livestock import housing
from frappe_livestock.livestock.metrics import batch_metrics
from frappe_livestock.tests.factories import (
	_ensure,
	_item,
	_warehouse,
	make_broiler_setup,
	other_company,
	receive_chicks,
)

TODAY = "2026-12-04"
FIRST = "T-BRL-2026-11-30"
SECOND = "T-BRL-2026-12-01"
CHAIN = {
	"Purchase Order": "purchase_order",
	"Purchase Receipt": "purchase_receipt",
	"Purchase Invoice": "purchase_invoice",
	"Payment Entry": "payment_entry",
}


class TestDashboardPurchase(ERPNextTestSuite):
	def setUp(self):
		# Frappe caches each doctype's new-doc defaults per process, today's date included
		frappe.local.new_doc_templates.clear()
		self.setup = make_broiler_setup()
		self.company = self.setup["company"]
		self.supplier = self.setup["supplier"]
		for slot in self.setup["brooder_slots"] + self.setup["grow_slots"]:
			frappe.db.set_value(
				"Warehouse", slot, {"livestock_occupied_by": None, "livestock_last_emptied_on": "2026-11-01"}
			)
		frappe.db.set_value(
			"Project", {"livestock_status": ["in", ["Growing", "Selling"]]}, "livestock_status", "Completed"
		)
		housing.ensure_all_slot_workstations(self.company)
		self.frozen = freeze_time(f"{TODAY} 12:00:00")
		self.frozen.__enter__()
		self.addCleanup(self.frozen.__exit__, None, None, None)

	def _buy(self, items, key, invoice_date=TODAY, invoice_number=None, supplier=None):
		return purchase.create_livestock_purchase(
			self.company, supplier or self.supplier, items, key, invoice_number, invoice_date
		)

	def _rows(self, doctype, name):
		return {
			row.item_code: row
			for row in frappe.get_all(
				f"{doctype} Item",
				filters={"parent": name},
				fields=["item_code", "project", "warehouse"]
				if doctype != "Purchase Invoice"
				else ["item_code", "project"],
			)
		}

	def _counts(self):
		return {doctype: frappe.db.count(doctype) for doctype in (*CHAIN, "Project")}

	def _refused(self, items, message, **kwargs):
		before = self._counts()
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._buy(items, kwargs.pop("key", "refused"), **kwargs)
		self.assertIn(message, str(ctx.exception))
		self.assertEqual(self._counts(), before)

	def test_feed_only_two_batches(self):
		receive_chicks(100, "2026-11-30")
		receive_chicks(100, "2026-12-01")
		cost = {b: batch_metrics(b)["cost_to_date"] for b in (FIRST, SECOND)}
		result = self._buy(
			[
				{"item_code": "T-Feed", "qty": 10, "rate": 2, "batch": FIRST},
				{"item_code": "T-Medicine", "qty": 5, "rate": 3, "batch": SECOND},
			],
			"two-batches",
		)
		self.assertIsNone(result["batch"])
		slot = {b: frappe.db.get_value("Project", b, "livestock_slot") for b in (FIRST, SECOND)}
		for doctype, name in (
			("Purchase Order", result["purchase_order"]),
			("Purchase Receipt", result["purchase_receipt"]),
			("Purchase Invoice", result["purchase_invoice"]),
		):
			rows = self._rows(doctype, name)
			self.assertEqual(rows["T-Feed"].project, FIRST)
			self.assertEqual(rows["T-Medicine"].project, SECOND)
			if doctype != "Purchase Invoice":
				self.assertEqual(rows["T-Feed"].warehouse, slot[FIRST])
				self.assertEqual(rows["T-Medicine"].warehouse, slot[SECOND])
		self.assertEqual(frappe.db.get_value("Payment Entry", result["payment_entry"], "docstatus"), 1)
		pi = frappe.get_doc("Purchase Invoice", result["purchase_invoice"])
		self.assertEqual(pi.livestock_purchase, 1)
		self.assertEqual(pi.livestock_request_key, "two-batches")
		self.assertAlmostEqual(batch_metrics(FIRST)["cost_to_date"] - cost[FIRST], 20)
		self.assertAlmostEqual(batch_metrics(SECOND)["cost_to_date"] - cost[SECOND], 15)

	def test_chicks_and_feed_feed_goes_to_new_batch(self):
		# one other batch is active: the feed must still go to the new batch, not be guessed onto it
		receive_chicks(100, "2026-11-30")
		result = self._buy(
			[
				{"item_code": "T-Day-Old Chick", "qty": 200, "rate": 1},
				{"item_code": "T-Feed", "qty": 10, "rate": 2},
			],
			"mixed",
		)
		code = f"T-BRL-{TODAY}"
		self.assertEqual(result["batch"], code)
		slot = frappe.db.get_value("Project", code, "livestock_slot")
		self.assertTrue(slot)
		self.assertNotEqual(slot, frappe.db.get_value("Project", FIRST, "livestock_slot"))
		self.assertFalse(self._rows("Purchase Order", result["purchase_order"])["T-Feed"].project)
		pr = self._rows("Purchase Receipt", result["purchase_receipt"])
		self.assertEqual((pr["T-Feed"].project, pr["T-Feed"].warehouse), (code, slot))
		self.assertEqual(pr["T-Day-Old Chick"].project, code)
		pi = self._rows("Purchase Invoice", result["purchase_invoice"])
		self.assertEqual(pi["T-Feed"].project, code)
		self.assertAlmostEqual(batch_metrics(code)["cost_to_date"], 220)

	def test_chick_purchase_needs_no_default_warehouse(self):
		# a live site may set no default warehouse anywhere: the order must name the side itself
		frappe.db.set_single_value("Stock Settings", "default_warehouse", None)
		frappe.db.delete("Item Default", {"parent": ["in", ["T-Day-Old Chick", "T-Feed"]]})
		frappe.clear_cache()
		result = self._buy(
			[
				{"item_code": "T-Day-Old Chick", "qty": 200, "rate": 1},
				{"item_code": "T-Feed", "qty": 10, "rate": 2},
			],
			"no-defaults",
		)
		slot = frappe.db.get_value("Project", result["batch"], "livestock_slot")
		for doctype in ("Purchase Order", "Purchase Receipt"):
			rows = self._rows(doctype, result[CHAIN[doctype]])
			self.assertEqual(rows["T-Day-Old Chick"].warehouse, slot)
			self.assertEqual(rows["T-Feed"].warehouse, slot)

	def test_backdated_purchase_dates_batch_and_ledger(self):
		result = self._buy(
			[{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}], "backdated", "2026-12-01"
		)
		self.assertEqual(result["batch"], SECOND)
		self.assertEqual(
			str(frappe.db.get_value("Project", SECOND, "livestock_placement_date")), "2026-12-01"
		)
		dates = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_no": result["purchase_receipt"], "is_cancelled": 0},
			pluck="posting_date",
		)
		self.assertTrue(dates)
		self.assertEqual({str(d) for d in dates}, {"2026-12-01"})
		for doctype, name in (
			("Purchase Invoice", result["purchase_invoice"]),
			("Payment Entry", result["payment_entry"]),
		):
			self.assertEqual(str(frappe.db.get_value(doctype, name, "posting_date")), "2026-12-01")
		self.assertEqual(
			str(frappe.db.get_value("Purchase Order", result["purchase_order"], "transaction_date")),
			"2026-12-01",
		)

	def test_non_livestock_item_refused(self):
		_item("T-Spanner")
		self._refused(
			[{"item_code": "T-Spanner", "qty": 1, "rate": 5}], "use a general purchase for T-Spanner"
		)

	def test_chick_item_of_another_company_refused(self):
		# a hand-crafted call, not the dashboard lookup (which only offers this company's items)
		other_shop = _warehouse("T-Other Shop", other_company())
		frappe.db.set_value("Livestock Template", self.setup["template"], "selling_warehouse", other_shop)
		self._refused([{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}], "belongs to another company")

	def test_foreign_currency_supplier_refused(self):
		company_currency = frappe.db.get_value("Company", self.company, "default_currency")
		foreign = next(
			code
			for code in ("USD", "EUR", "GBP")
			if code != company_currency and frappe.db.exists("Currency", code)
		)
		supplier = _ensure(
			"Supplier",
			"T-Foreign Supplier",
			supplier_name="T-Foreign Supplier",
			supplier_group="T-Supplier Group",
		)
		frappe.db.set_value("Supplier", supplier, "default_currency", foreign)
		self._refused(
			[{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}],
			f"is paid in {foreign}",
			supplier=supplier,
		)

	def test_two_chick_rows_refused(self):
		chick = {"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}
		self._refused([chick, chick], "one chick row")

	def test_feed_without_batch_refused(self):
		receive_chicks(100, "2026-11-30")
		self._refused([{"item_code": "T-Feed", "qty": 10, "rate": 2}], "needs a batch")

	def test_feed_naming_batch_with_chicks_refused(self):
		receive_chicks(100, "2026-11-30")
		self._refused(
			[
				{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1},
				{"item_code": "T-Feed", "qty": 10, "rate": 2, "batch": FIRST},
			],
			"new batch",
		)

	def test_future_date_refused(self):
		self._refused(
			[{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}], "future", invoice_date="2026-12-05"
		)

	def test_duplicate_invoice_number_refused(self):
		receive_chicks(100, "2026-11-30")
		row = {"item_code": "T-Feed", "qty": 10, "rate": 2, "batch": FIRST}
		self._buy([row], "first", invoice_number="INV-LV-1")
		self._refused([row], "INV-LV-1", invoice_number="INV-LV-1", key="second")

	def test_no_free_side_refused(self):
		receive_chicks(100, "2026-11-30")
		receive_chicks(100, "2026-12-01")
		self._refused([{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}], "No free slot")

	def test_feed_dated_outside_batch_life_refused(self):
		receive_chicks(100, "2026-12-01")
		row = {"item_code": "T-Feed", "qty": 10, "rate": 2, "batch": SECOND}
		self._refused([row], f"{SECOND} was not on the farm on 2026-11-30", invoice_date="2026-11-30")
		frappe.db.set_value("Project", SECOND, "livestock_ended_on", "2026-12-03")
		self._refused([row], f"{SECOND} was not on the farm on {TODAY}")

	def test_same_key_twice_creates_once(self):
		items = [{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}]
		first = self._buy(items, "once")
		before = self._counts()
		self.assertEqual(self._buy(items, "once"), first)
		self.assertEqual(self._counts(), before)
		other = _ensure(
			"Supplier", "T-Supplier 2", supplier_name="T-Supplier 2", supplier_group="T-Supplier Group"
		)
		with self.assertRaises(frappe.ValidationError):
			self._buy(items, "once", supplier=other)
		with self.assertRaises(frappe.ValidationError):
			self._buy(items, "")
		with self.assertRaises(frappe.ValidationError):
			self._buy(items, "x" * 101)
		self.assertEqual(self._counts(), before)

	def test_cancel_and_amend_input_purchase(self):
		receive_chicks(100, "2026-11-30")
		cost = batch_metrics(FIRST)["cost_to_date"]
		old = self._buy([{"item_code": "T-Feed", "qty": 10, "rate": 2, "batch": FIRST}], "input")
		new = purchase.amend_livestock_purchase(
			old["purchase_invoice"],
			self.company,
			self.supplier,
			[{"item_code": "T-Feed", "qty": 20, "rate": 2, "batch": FIRST}],
			"input-amend",
		)
		for doctype, field in CHAIN.items():
			self.assertEqual(frappe.db.get_value(doctype, old[field], "docstatus"), 2)
			self.assertEqual(frappe.db.get_value(doctype, new[field], "docstatus"), 1)
		pi = frappe.get_doc("Purchase Invoice", new["purchase_invoice"])
		self.assertEqual(pi.amended_from, old["purchase_invoice"])
		self.assertEqual(pi.livestock_purchase, 1)
		self.assertEqual(self._rows("Purchase Receipt", new["purchase_receipt"])["T-Feed"].project, FIRST)
		self.assertAlmostEqual(batch_metrics(FIRST)["cost_to_date"] - cost, 40)

		cancelled = purchase.cancel_livestock_purchase(new["purchase_invoice"])["cancelled"]
		self.assertEqual(
			cancelled,
			[new["payment_entry"], new["purchase_invoice"], new["purchase_receipt"], new["purchase_order"]],
		)
		for doctype, field in CHAIN.items():
			self.assertEqual(frappe.db.get_value(doctype, new[field], "docstatus"), 2)
		self.assertAlmostEqual(batch_metrics(FIRST)["cost_to_date"], cost)

	def test_amend_chick_purchase_before_activity_makes_new_batch(self):
		old = self._buy([{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}], "chicks")
		new = purchase.amend_livestock_purchase(
			old["purchase_invoice"],
			self.company,
			self.supplier,
			[{"item_code": "T-Day-Old Chick", "qty": 120, "rate": 1}],
			"chicks-amend",
			invoice_date="2026-12-02",
		)
		self.assertEqual(new["batch"], "T-BRL-2026-12-02")
		self.assertEqual(frappe.db.get_value("Project", old["batch"], "livestock_status"), "Cancelled")
		self.assertEqual(frappe.db.get_value("Project", new["batch"], "livestock_status"), "Growing")
		self.assertEqual(frappe.db.get_value("Project", new["batch"], "livestock_placed_qty"), 120)

	def test_amend_chick_purchase_into_only_free_side(self):
		# both sides full: amending a chick purchase may reuse the side its own batch frees
		receive_chicks(100, "2026-11-30")
		old = self._buy([{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}], "full")
		new = purchase.amend_livestock_purchase(
			old["purchase_invoice"],
			self.company,
			self.supplier,
			[{"item_code": "T-Day-Old Chick", "qty": 90, "rate": 1}],
			"full-amend",
		)
		self.assertEqual(
			frappe.db.get_value("Project", new["batch"], "livestock_slot"),
			frappe.db.get_value("Project", old["batch"], "livestock_slot"),
		)

	def test_amend_chick_purchase_after_activity_refused_untouched(self):
		old = self._buy([{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}], "active")
		batch_api.log_mortality(old["batch"], 2, posting_date=TODAY)
		with self.assertRaises(frappe.ValidationError) as ctx:
			purchase.amend_livestock_purchase(
				old["purchase_invoice"],
				self.company,
				self.supplier,
				[{"item_code": "T-Day-Old Chick", "qty": 120, "rate": 1}],
				"active-amend",
			)
		self.assertIn("already has deaths", str(ctx.exception))
		with self.assertRaises(frappe.ValidationError) as ctx:
			purchase.cancel_livestock_purchase(old["purchase_invoice"])
		self.assertIn("already has deaths", str(ctx.exception))
		for doctype, field in CHAIN.items():
			self.assertEqual(frappe.db.get_value(doctype, old[field], "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("Project", old["batch"], "livestock_status"), "Growing")

	def test_general_purchase_refused(self):
		_item("T-Spanner")
		pi = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"company": self.company,
				"supplier": self.supplier,
				"posting_date": TODAY,
				"set_posting_time": 1,
				"update_stock": 0,
				"items": [{"item_code": "T-Spanner", "qty": 1, "rate": 5}],
			}
		)
		pi.insert(ignore_permissions=True)
		pi.submit()
		with self.assertRaises(frappe.ValidationError) as ctx:
			purchase.cancel_livestock_purchase(pi.name)
		self.assertIn("this is a general purchase", str(ctx.exception))
		with self.assertRaises(frappe.ValidationError) as ctx:
			purchase.amend_livestock_purchase(
				pi.name, self.company, self.supplier, [{"item_code": "T-Feed", "qty": 1, "rate": 1}], "gen"
			)
		self.assertIn("this is a general purchase", str(ctx.exception))
		self.assertEqual(frappe.db.get_value("Purchase Invoice", pi.name, "docstatus"), 1)

	def test_awesome_amend_on_livestock_purchase_refused(self):
		receive_chicks(100, "2026-11-30")
		old = self._buy([{"item_code": "T-Feed", "qty": 10, "rate": 2, "batch": FIRST}], "awesome")
		# what awesome_dashboard's amend_full_purchase does, inside its own rolled-back transaction
		frappe.db.savepoint("awesome_amend")
		with self.assertRaises(frappe.ValidationError) as ctx:
			frappe.get_doc("Payment Entry", old["payment_entry"]).cancel()
			frappe.get_doc("Purchase Invoice", old["purchase_invoice"]).cancel()
			amended = frappe.copy_doc(frappe.get_doc("Purchase Invoice", old["purchase_invoice"]))
			amended.amended_from = old["purchase_invoice"]
			amended.docstatus = 0
			for row in amended.items:
				row.docstatus = 0
				row.project = None
			amended.insert()
		frappe.db.rollback(save_point="awesome_amend")
		self.assertIn("livestock purchase", str(ctx.exception))
		for doctype, field in CHAIN.items():
			self.assertEqual(frappe.db.get_value(doctype, old[field], "docstatus"), 1)

	def test_lookups(self):
		receive_chicks(100, "2026-11-30")
		items = {row["item_code"]: row for row in purchase.livestock_purchase_items(self.company)}
		self.assertEqual(items["T-Day-Old Chick"]["kind"], "chicks")
		self.assertEqual(items["T-Day-Old Chick"]["template"], "T-Broiler")
		self.assertEqual(items["T-Feed"]["kind"], "input")
		self.assertEqual(items["T-Feed"]["stock_uom"], "Nos")
		_item("T-Spanner")
		self.assertNotIn("T-Spanner", items)
		batches = {row["batch"]: row for row in purchase.purchase_batches(self.company)}
		self.assertEqual(batches[FIRST]["week"], 1)
		self.assertEqual(batches[FIRST]["location"], frappe.db.get_value("Project", FIRST, "livestock_slot"))
		self.assertIn(FIRST, batches[FIRST]["label"])

	def _as_user(self, email, *roles):
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": "Buyer", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.get_doc("User", email).add_roles(*roles)
		frappe.set_user(email)
		self.addCleanup(frappe.set_user, "Administrator")

	def test_purchase_roles_required(self):
		self._as_user("lv-purchase-clerk@example.com", "Purchase User", "Stock User")
		items = [{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}]
		self.assertRaises(frappe.PermissionError, self._buy, items, "clerk")
		self.assertRaises(frappe.PermissionError, purchase.cancel_livestock_purchase, "PI-X")
		self.assertRaises(frappe.PermissionError, purchase.livestock_purchase_items, self.company)

	def test_purchase_manager_alone_refused_up_front(self):
		self._as_user("lv-purchase-manager@example.com", "Purchase Manager")
		before = self._counts()
		with self.assertRaises(frappe.PermissionError) as ctx:
			self._buy([{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}], "manager-alone")
		self.assertIn(purchase.NEEDED_ROLES, str(ctx.exception))
		self.assertEqual(self._counts(), before)

	def test_minimum_roles_run_the_whole_chain(self):
		receive_chicks(100, "2026-11-30")
		buyer = "lv-purchase-buyer@example.com"
		self._as_user(buyer, "Purchase Manager", "Stock User", "Accounts User", "Projects User")
		before = self._counts()
		# chicks also need Manufacturing User (ERPNext's Production Plan): refused before anything is made
		with self.assertRaises(frappe.PermissionError) as ctx:
			self._buy([{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}], "buyer-no-mfg")
		self.assertIn("Production Plan", str(ctx.exception))
		self.assertEqual(self._counts(), before)
		frappe.set_user("Administrator")
		frappe.get_doc("User", buyer).add_roles("Manufacturing User")
		frappe.set_user(buyer)
		feed = self._buy([{"item_code": "T-Feed", "qty": 10, "rate": 2, "batch": FIRST}], "buyer-feed")
		chicks = self._buy(
			[
				{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1},
				{"item_code": "T-Feed", "qty": 5, "rate": 2},
			],
			"buyer-chicks",
		)
		self.assertEqual(chicks["batch"], f"T-BRL-{TODAY}")
		for result in (feed, chicks):
			for doctype, field in CHAIN.items():
				self.assertEqual(frappe.db.get_value(doctype, result[field], "docstatus"), 1)
		amended = purchase.amend_livestock_purchase(
			feed["purchase_invoice"],
			self.company,
			self.supplier,
			[{"item_code": "T-Feed", "qty": 12, "rate": 2, "batch": FIRST}],
			"buyer-amend",
		)
		self.assertEqual(len(purchase.cancel_livestock_purchase(amended["purchase_invoice"])["cancelled"]), 4)

	def test_failure_mid_chain_leaves_nothing(self):
		before = self._counts()
		batches = frappe.db.count("Batch")
		with mock.patch.object(
			purchase, "_payment_entry", side_effect=frappe.ValidationError("payment failed")
		) as payment:
			with self.assertRaises(frappe.ValidationError):
				self._buy(
					[
						{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1},
						{"item_code": "T-Feed", "qty": 5, "rate": 2},
					],
					"mid-chain",
				)
		# the Payment Entry step was reached, so PO, PR (with its batch) and PI had been made
		payment.assert_called_once()
		self.assertEqual(self._counts(), before)
		self.assertEqual(frappe.db.count("Batch"), batches)
		self.assertFalse(frappe.db.exists("Project", f"T-BRL-{TODAY}"))
		for slot in self.setup["brooder_slots"]:
			self.assertFalse(frappe.db.get_value("Warehouse", slot, "livestock_occupied_by"))
		self.assertFalse(frappe.db.exists("Purchase Invoice", {"livestock_request_key": "mid-chain"}))

	def test_amend_feed_onto_the_batch_it_cancels_refused(self):
		old = self._buy([{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1}], "cancelled-batch")
		with self.assertRaises(frappe.ValidationError) as ctx:
			purchase.amend_livestock_purchase(
				old["purchase_invoice"],
				self.company,
				self.supplier,
				[{"item_code": "T-Feed", "qty": 10, "rate": 2, "batch": old["batch"]}],
				"cancelled-batch-amend",
			)
		self.assertIn("amending the purchase cancels it", str(ctx.exception))
		for doctype, field in CHAIN.items():
			self.assertEqual(frappe.db.get_value(doctype, old[field], "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("Project", old["batch"], "livestock_status"), "Growing")

	def test_bad_numbers_refused(self):
		receive_chicks(100, "2026-11-30")
		for qty in (float("nan"), float("inf"), True, "abc", None):
			self._refused(
				[{"item_code": "T-Feed", "qty": qty, "rate": 2, "batch": FIRST}], "must be a number"
			)
		self._refused([{"item_code": "T-Feed", "qty": 1, "rate": False, "batch": FIRST}], "must be a number")

	def _buying_rate(self, item_code):
		return frappe.db.get_value(
			"Item Price", {"item_code": item_code, "price_list": "Standard Buying"}, "price_list_rate"
		)

	def test_purchase_saves_buying_rates(self):
		# like the general purchase: each row's rate becomes the item's buying price
		receive_chicks(100, "2026-11-30")
		frappe.db.delete("Item Price", {"item_code": ["in", ["T-Feed", "T-Medicine", "T-Day-Old Chick"]]})
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": "T-Feed",
				"price_list": "Standard Buying",
				"price_list_rate": 9,
			}
		).insert()
		old = self._buy(
			[
				{"item_code": "T-Feed", "qty": 10, "rate": 2.5, "batch": FIRST},
				{"item_code": "T-Medicine", "qty": 1, "rate": 0, "batch": FIRST},
			],
			"prices",
		)
		self.assertEqual(self._buying_rate("T-Feed"), 2.5)
		self.assertEqual(
			frappe.db.count("Item Price", {"item_code": "T-Feed", "price_list": "Standard Buying"}), 1
		)
		# a free row is not a price
		self.assertIsNone(self._buying_rate("T-Medicine"))
		purchase.amend_livestock_purchase(
			old["purchase_invoice"],
			self.company,
			self.supplier,
			[{"item_code": "T-Feed", "qty": 10, "rate": 3, "batch": FIRST}],
			"prices-amend",
		)
		self.assertEqual(self._buying_rate("T-Feed"), 3)
		self._buy([{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 0.85}], "prices-chicks")
		self.assertEqual(self._buying_rate("T-Day-Old Chick"), 0.85)
		items = {row["item_code"]: row for row in purchase.livestock_purchase_items(self.company)}
		self.assertEqual(items["T-Feed"]["buying_rate"], 3)
		self.assertEqual(items["T-Day-Old Chick"]["buying_rate"], 0.85)
		self.assertIsNone(items["T-Medicine"]["buying_rate"])

	def test_failed_purchase_keeps_old_buying_rate(self):
		receive_chicks(100, "2026-11-30")
		frappe.db.delete("Item Price", {"item_code": "T-Feed"})
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": "T-Feed",
				"price_list": "Standard Buying",
				"price_list_rate": 9,
			}
		).insert()
		with mock.patch.object(
			purchase, "_payment_entry", side_effect=frappe.ValidationError("payment failed")
		):
			with self.assertRaises(frappe.ValidationError):
				self._buy([{"item_code": "T-Feed", "qty": 10, "rate": 2, "batch": FIRST}], "prices-failed")
		self.assertEqual(self._buying_rate("T-Feed"), 9)
