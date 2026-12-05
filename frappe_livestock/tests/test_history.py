import frappe
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time
from frappe.utils import getdate

from frappe_livestock.api import dashboard, purchase
from frappe_livestock.livestock import history, housing
from frappe_livestock.tests.factories import make_broiler_setup, run_to_selling

CODE = "T-BRL-2026-12-01"


class TestHistory(ERPNextTestSuite):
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

	def _sell_all(self, on="2027-01-22"):
		with freeze_time(f"{on} 12:00:00"):
			si = create_sales_invoice(
				company=self.setup["company"],
				item_code="T-Broiler",
				qty=500,
				rate=5,
				warehouse=self.setup["selling_warehouse"],
				update_stock=1,
				posting_date=on,
				use_serial_batch_fields=1,
				do_not_save=True,
			)
			si.items[0].batch_no = f"{CODE}-S2"
			si.insert(ignore_permissions=True)
			si.submit()

	def test_stays_follow_moves(self):
		run_to_selling(500, "2026-12-01", "2026-12-29", "2027-01-19")

		stays = history.stays(CODE)

		self.assertEqual(
			[(str(s["from"]), s["to"] and str(s["to"])) for s in stays],
			[("2026-12-01", "2026-12-28"), ("2026-12-29", "2027-01-18"), ("2027-01-19", None)],
		)
		self.assertIn(stays[0]["location"], self.setup["brooder_slots"])
		self.assertIn(stays[1]["location"], self.setup["grow_slots"])
		self.assertEqual(stays[2]["location"], self.setup["selling_warehouse"])
		self.assertEqual([s["stage"] for s in stays], ["T-Day-Old Chick", "T-Broiler Grower", "T-Broiler"])

	def test_mixed_purchase_keeps_the_chick_as_first_stage(self):
		# the feed row is first, as the dashboard flow allows: the stay still starts at the chick
		result = purchase.create_livestock_purchase(
			self.setup["company"],
			self.setup["supplier"],
			[
				{"item_code": "T-Feed", "qty": 10, "rate": 2},
				{"item_code": "T-Day-Old Chick", "qty": 100, "rate": 1},
			],
			"mixed-feed-first",
		)
		stays = history.stays(result["batch"])
		self.assertEqual(stays[0]["stage"], "T-Day-Old Chick")
		on = str(getdate())
		detail = dashboard.batch_detail(result["batch"], on, on)
		self.assertEqual(detail["weeks"][0]["stage"], "T-Day-Old Chick")

	def test_last_stay_ends_on_sell_out(self):
		run_to_selling(500, "2026-12-01", "2026-12-29", "2027-01-19")
		self._sell_all()

		self.assertEqual(getdate(history.stays(CODE)[-1]["to"]), getdate("2027-01-22"))

	def test_occupancy_selling_batch_holds_grow_side_until_ended(self):
		run_to_selling(500, "2026-12-01", "2026-12-29", "2027-01-19")
		brooder_side, grow_side = (s["location"] for s in history.stays(CODE)[:2])
		self._sell_all()
		company = self.setup["company"]

		selling = history.occupancy(company, "2027-01-20")
		self.assertEqual(selling[grow_side], CODE)
		self.assertIsNone(selling[brooder_side])
		self.assertNotIn(self.setup["selling_warehouse"], selling)
		# held through the sell-out day, free the day after
		self.assertEqual(history.occupancy(company, "2027-01-22")[grow_side], CODE)
		self.assertIsNone(history.occupancy(company, "2027-01-23")[grow_side])
		# before placement the batch held nothing
		self.assertNotIn(CODE, history.occupancy(company, "2026-11-30").values())
		self.assertEqual(history.occupancy(company, "2026-12-28")[brooder_side], CODE)

	def test_location_and_status_as_of_past_date(self):
		run_to_selling(500, "2026-12-01", "2026-12-29", "2027-01-19")
		brooder_side = history.stays(CODE)[0]["location"]

		self.assertEqual(history.location_as_of(CODE, "2026-12-28"), brooder_side)
		self.assertIn(brooder_side, self.setup["brooder_slots"])
		self.assertEqual(history.status_as_of(CODE, "2026-12-28"), "Growing")
		self.assertEqual(history.location_as_of(CODE, "2027-01-20"), self.setup["selling_warehouse"])
		self.assertEqual(history.status_as_of(CODE, "2027-01-20"), "Selling")
		self.assertIsNone(history.location_as_of(CODE, "2026-11-30"))
		self.assertIsNone(history.status_as_of(CODE, "2026-11-30"))

		self._sell_all()
		self.assertEqual(history.status_as_of(CODE, "2027-01-21"), "Selling")
		self.assertEqual(history.status_as_of(CODE, "2027-01-22"), "Completed")
