import frappe
from erpnext.tests.utils import ERPNextTestSuite

from frappe_livestock.api import dashboard
from frappe_livestock.livestock.dashboard_role import DASHBOARD_ROLE
from frappe_livestock.tests.factories import _warehouse, make_broiler_setup, other_company


class TestBirdPrices(ERPNextTestSuite):
	def setUp(self):
		self.setup = make_broiler_setup()
		self.company = self.setup["company"]
		frappe.db.delete("Item Price", {"item_code": ["in", ["T-Broiler", "T-Feed"]]})

	def _birds(self):
		return {row["item_code"]: row for row in dashboard.bird_prices(self.company)["birds"]}

	def _selling_rate(self, item_code):
		return frappe.db.get_value(
			"Item Price", {"item_code": item_code, "price_list": "Standard Selling"}, "price_list_rate"
		)

	def test_lists_each_templates_final_bird(self):
		result = dashboard.bird_prices(self.company)
		self.assertEqual(result["price_list"], "Standard Selling")
		birds = self._birds()
		# the final stage's item is what the till sells; earlier stages and chicks are not sold
		self.assertNotIn("T-Broiler Grower", birds)
		self.assertNotIn("T-Day-Old Chick", birds)
		self.assertEqual(birds["T-Broiler"]["template"], "T-Broiler")
		self.assertIsNone(birds["T-Broiler"]["rate"])

	def test_set_creates_then_updates_the_selling_price(self):
		row = dashboard.set_bird_price(self.company, "T-Broiler", 6.5)
		self.assertEqual(row["rate"], 6.5)
		self.assertEqual(self._selling_rate("T-Broiler"), 6.5)
		dashboard.set_bird_price(self.company, "T-Broiler", "7")
		self.assertEqual(self._selling_rate("T-Broiler"), 7)
		self.assertEqual(
			frappe.db.count("Item Price", {"item_code": "T-Broiler", "price_list": "Standard Selling"}), 1
		)
		self.assertEqual(self._birds()["T-Broiler"]["rate"], 7)

	def test_only_the_companys_birds(self):
		self.assertNotIn(
			"T-Broiler", {r["item_code"] for r in dashboard.bird_prices(other_company())["birds"]}
		)
		self.assertRaisesRegex(
			frappe.ValidationError,
			"T-Feed is not a bird",
			dashboard.set_bird_price,
			self.company,
			"T-Feed",
			3,
		)
		other_shop = _warehouse("T-Other Shop", other_company())
		frappe.db.set_value("Livestock Template", self.setup["template"], "selling_warehouse", other_shop)
		self.assertRaisesRegex(
			frappe.ValidationError,
			"T-Broiler is not a bird",
			dashboard.set_bird_price,
			self.company,
			"T-Broiler",
			3,
		)
		self.assertIsNone(self._selling_rate("T-Broiler"))

	def test_bad_rates_refused(self):
		for rate in (0, -1, "abc", None, float("nan"), True):
			with self.assertRaises(frappe.ValidationError, msg=repr(rate)):
				dashboard.set_bird_price(self.company, "T-Broiler", rate)
		self.assertIsNone(self._selling_rate("T-Broiler"))

	def _as_user(self, email, *roles):
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": "Pricer", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.get_doc("User", email).add_roles(*roles)
		frappe.set_user(email)
		self.addCleanup(frappe.set_user, "Administrator")

	def test_roles(self):
		self._as_user("lv-price-clerk@example.com", "Sales User", "Stock User")
		self.assertRaises(frappe.PermissionError, dashboard.bird_prices, self.company)
		self.assertRaises(frappe.PermissionError, dashboard.set_bird_price, self.company, "T-Broiler", 6)
		frappe.set_user("Administrator")
		self._as_user("lv-price-manager@example.com", "Sales Manager")
		dashboard.set_bird_price(self.company, "T-Broiler", 6)
		self.assertEqual(self._selling_rate("T-Broiler"), 6)

	def test_dashboard_role(self):
		if not frappe.db.exists("Role", DASHBOARD_ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": DASHBOARD_ROLE}).insert(ignore_permissions=True)
		self._as_user("lv-price-dashboard@example.com", DASHBOARD_ROLE)
		self.assertIn("T-Broiler", self._birds())
		dashboard.set_bird_price(self.company, "T-Broiler", 6)
		self.assertEqual(self._selling_rate("T-Broiler"), 6)
