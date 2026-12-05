"""The dashboard role covers the livestock pages (spec §9.1).

A user whose only role is Awesome Dashboard User can call every dashboard method:
farm_overview, batches_in_period, batch_detail, log_deaths, move_preview, confirm_move,
create/amend/cancel_livestock_purchase. frappe_livestock adds what the livestock methods
need to the role awesome_dashboard owns; the desk methods keep their own role checks.
"""

import json
from unittest import mock

import frappe
from erpnext.tests.permission_test_utils import as_user
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.api import dashboard, purchase
from frappe_livestock.livestock import housing
from frappe_livestock.livestock.dashboard_role import (
	DASHBOARD_ROLE,
	LIVESTOCK_DASHBOARD_PERMISSIONS,
	ensure_dashboard_role_permissions,
)
from frappe_livestock.tests.factories import make_broiler_setup, receive_chicks

CODE = "T-BRL-2026-12-01"
API_USER = "lv-dash-role@example.com"

# What awesome_dashboard grants in production (its installer.DASHBOARD_PERMISSIONS), needed
# here because awesome is not installed on this site: the purchase chain's doctypes plus
# the reads the dashboard pages need. Kept in the test so the dict under test keeps its
# production meaning (what awesome does NOT already grant).
TEST_SITE_EXTRA_PERMISSIONS = {
	"Account": {"read": 1},
	"Cost Center": {"read": 1, "create": 1},
	"Item": {"read": 1, "write": 1, "create": 1},
	"Item Group": {"read": 1},
	"Mode of Payment": {"read": 1},
	"Payment Entry": {"read": 1, "write": 1, "create": 1, "submit": 1, "cancel": 1, "amend": 1},
	"Purchase Invoice": {"read": 1, "write": 1, "create": 1, "submit": 1, "cancel": 1, "amend": 1},
	"Purchase Order": {"read": 1, "write": 1, "create": 1, "submit": 1, "cancel": 1, "amend": 1},
	"Purchase Receipt": {"read": 1, "write": 1, "create": 1, "submit": 1, "cancel": 1, "amend": 1},
	"Serial and Batch Bundle": {"read": 1, "write": 1, "create": 1, "submit": 1},
	"Supplier": {"read": 1, "write": 1, "create": 1},
	"Warehouse": {"read": 1},
}


class TestDashboardRole(ERPNextTestSuite):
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

	def _grant(self, role: str, perms: dict) -> None:
		"""Awesome's grant pattern: add the missing rule, extend the existing one, never fixtures."""
		from frappe.permissions import add_permission, update_permission_property

		for doctype, ptypes in perms.items():
			for ptype in ptypes:
				existing = frappe.db.get_value(
					"Custom DocPerm",
					{"parent": doctype, "role": role, "permlevel": 0},
					"name",
				)
				if not existing:
					add_permission(doctype, role, ptype=ptype)
				elif not frappe.db.get_value("Custom DocPerm", existing, ptype):
					update_permission_property(doctype, role, 0, ptype, 1)

	def _ensure_role_and_grants(self) -> str:
		"""Idempotent, committed: the role, its livestock grants, the test site's awesome
		grants, and a user holding only the role (awesome's _ensure_api_user shape)."""
		if not frappe.db.exists("Role", DASHBOARD_ROLE):
			frappe.get_doc(
				{"doctype": "Role", "role_name": DASHBOARD_ROLE, "desk_access": 0, "is_custom": 1}
			).insert(ignore_permissions=True)
		installed = frappe.get_installed_apps()
		with mock.patch.object(frappe, "get_installed_apps", return_value=[*installed, "awesome_dashboard"]):
			ensure_dashboard_role_permissions()
		self._grant(DASHBOARD_ROLE, TEST_SITE_EXTRA_PERMISSIONS)
		if not frappe.db.exists("User", API_USER):
			frappe.get_doc(
				{"doctype": "User", "email": API_USER, "first_name": "Dashboard", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		user = frappe.get_doc("User", API_USER)
		if [r.role for r in user.roles] != [DASHBOARD_ROLE]:
			user.set("roles", [])
			user.append("roles", {"role": DASHBOARD_ROLE})
			user.save(ignore_permissions=True)
		frappe.db.commit()
		return API_USER

	def _perms_of(self, role: str):
		return frappe.get_all(
			"Custom DocPerm",
			filters={"role": role, "parent": ["in", sorted(LIVESTOCK_DASHBOARD_PERMISSIONS)]},
			fields=["parent", "read", "write", "create", "submit", "cancel", "amend", "delete"],
			order_by="parent",
		)

	def test_role_gets_livestock_permissions(self):
		before = self._perms_of("System Manager")
		user = self._ensure_role_and_grants()
		self.assertEqual([r.role for r in frappe.get_doc("User", user).roles], [DASHBOARD_ROLE])
		for doctype, ptypes in LIVESTOCK_DASHBOARD_PERMISSIONS.items():
			for ptype in ptypes:
				self.assertTrue(
					frappe.db.get_value(
						"Custom DocPerm",
						{"parent": doctype, "role": DASHBOARD_ROLE, "permlevel": 0},
						ptype,
					),
					f"{doctype} {ptype}",
				)
		first = self._perms_of(DASHBOARD_ROLE)
		installed = frappe.get_installed_apps()
		with mock.patch.object(frappe, "get_installed_apps", return_value=[*installed, "awesome_dashboard"]):
			ensure_dashboard_role_permissions()
		frappe.db.commit()
		self.assertEqual(self._perms_of(DASHBOARD_ROLE), first)
		self.assertEqual(self._perms_of("System Manager"), before)

	def test_dashboard_role_alone_runs_every_method(self):
		user = self._ensure_role_and_grants()
		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-29 12:00:00"):
			with as_user(user):
				overview = dashboard.farm_overview(
					self.company, "2026-12-01", "2026-12-29", "2026-11-01", "2026-11-30"
				)
				json.dumps(overview)
				self.assertTrue(overview["cards"]["alive"]["value"] >= 500)
				in_period = dashboard.batches_in_period(self.company, "2026-11-01", "2026-12-31")
				json.dumps(in_period)
				self.assertIn(CODE, [b["batch"] for b in in_period["batches"]])
				detail = dashboard.batch_detail(CODE, "2026-12-01", "2026-12-29")
				json.dumps(detail)
				self.assertEqual(detail["batch"]["batch"], CODE)
				after_deaths = dashboard.log_deaths(CODE, 1, "k-role-death")
				self.assertEqual(after_deaths["as_of"]["deaths"], 1)
				preview = dashboard.move_preview(CODE)
				self.assertIsNotNone(preview)
				after_move = dashboard.confirm_move(
					CODE, "2026-12-29", "k-role-move", self.setup["grow_slots"][0]
				)
				self.assertEqual(after_move["batch"], CODE)
				created = purchase.create_livestock_purchase(
					self.company,
					self.supplier,
					[
						{"item_code": "T-Day-Old Chick", "qty": 50, "rate": 1},
						{"item_code": "T-Feed", "qty": 10, "rate": 2},
					],
					"role-create-1",
					invoice_date="2026-12-29",
				)
				self.assertTrue(created["batch"])
				amended = purchase.amend_livestock_purchase(
					created["purchase_invoice"],
					self.company,
					self.supplier,
					[
						{"item_code": "T-Day-Old Chick", "qty": 50, "rate": 1},
						{"item_code": "T-Feed", "qty": 10, "rate": 2},
					],
					"role-amend-1",
					invoice_date="2026-12-29",
				)
				self.assertTrue(amended["batch"])
				cancelled = purchase.cancel_livestock_purchase(amended["purchase_invoice"])
				self.assertEqual(len(cancelled["cancelled"]), 4)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 1)

	def test_without_awesome_dashboard_nothing_is_granted(self):
		# awesome_dashboard is genuinely not installed on this site: no patch, so the
		# installed-apps check no-ops first — nothing is created and nothing raises.
		before_role = frappe.db.exists("Role", DASHBOARD_ROLE)
		before_perms = frappe.get_all("Custom DocPerm", filters={"role": DASHBOARD_ROLE}, pluck="name")
		ensure_dashboard_role_permissions()
		self.assertEqual(frappe.db.exists("Role", DASHBOARD_ROLE), before_role)
		self.assertEqual(
			frappe.get_all("Custom DocPerm", filters={"role": DASHBOARD_ROLE}, pluck="name"),
			before_perms,
		)
		# With awesome present but the role absent (hidden here: Roles refuse deletion,
		# "disable instead"), the role check no-ops next — still nothing granted.
		real_exists = frappe.db.exists

		def _without_role(doctype, name=None, filters=None, *args, **kwargs):
			if doctype == "Role" and (
				name == DASHBOARD_ROLE
				or (isinstance(filters, dict) and filters.get("role_name") == DASHBOARD_ROLE)
			):
				return None
			return real_exists(doctype, name, filters, *args, **kwargs)

		installed = frappe.get_installed_apps()
		with (
			mock.patch.object(frappe, "get_installed_apps", return_value=[*installed, "awesome_dashboard"]),
			mock.patch.object(frappe.db, "exists", side_effect=_without_role),
		):
			ensure_dashboard_role_permissions()
		self.assertEqual(frappe.db.exists("Role", DASHBOARD_ROLE), before_role)
		self.assertEqual(
			frappe.get_all("Custom DocPerm", filters={"role": DASHBOARD_ROLE}, pluck="name"),
			before_perms,
		)
