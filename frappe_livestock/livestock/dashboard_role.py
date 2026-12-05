"""The dashboard role's livestock grants (spec §9.1).

awesome_dashboard creates the role ``Awesome Dashboard User`` and grants what its own
pages need; frappe_livestock adds what the livestock methods need to that SAME role, so
one role covers every dashboard page. awesome owns the Role: this module never creates
it and no-ops unless awesome_dashboard is installed and the role exists.

Grants follow awesome's installer pattern (``frappe.permissions.add_permission`` /
``update_permission_property``), NEVER synced Custom DocPerm fixtures: a fixture replaces
the doctype's whole standard permission set and silently strips everyone else.
"""

import frappe

DASHBOARD_ROLE = "Awesome Dashboard User"

# What the livestock dashboard methods need that awesome does not already grant.
# Reads already check Company/Project read themselves; these grants supply the ptypes.
# (Company read comes from awesome in production; it is listed here because the methods
# throw without it and the role-only test runs where awesome's grants are absent.)
LIVESTOCK_DASHBOARD_PERMISSIONS = {
	# batches are counted and shelved by Batch No (receipts number them, selling picks them)
	"Batch": {"read": 1, "write": 1, "create": 1},
	# stage manufacturing references the template's BOM
	"BOM": {"read": 1},
	# every read throws without Company read; the methods' own checks still fence companies
	"Company": {"read": 1},
	# reads filter week cards by Job Card read; repeats are detected through its death rows;
	# starting a stage submits its Work Order, whose on_submit creates the week's cards
	"Job Card": {"read": 1, "create": 1},
	"Livestock Settings": {"read": 1},
	# chick rows resolve their template; the batch picker lists its items
	"Livestock Template": {"read": 1},
	# the purchase chain refuses up front without Production Plan read when chicks ride along
	"Production Plan": {"read": 1},
	# reads filter batches by Project read; deaths and moves require Project write
	"Project": {"read": 1, "write": 1},
	# repeats are detected through keyed entries; selling deaths are Material Issues
	"Stock Entry": {"read": 1},
	# moves are booked against the stage's submitted Work Order; closing its week cards
	# saves the order through ERPNext's on_submit, which carries no ignore flag (write),
	# saving a submitted order passes the docstatus-transition check (submit), and
	# cancelling a chick purchase cancels its plan, whose on_cancel deletes the draft
	# stage orders inside ERPNext with no ignore flag (delete)
	"Work Order": {"read": 1, "write": 1, "submit": 1, "delete": 1},
	# slots are Workstations; the move books against them
	"Workstation": {"read": 1},
	# awesome grants the rest; amending/cancelling a livestock purchase cancels the
	# receipt's auto-created bundles through ERPNext's stock controller (no ignore flag)
	"Serial and Batch Bundle": {"cancel": 1},
}


def has_dashboard_role() -> bool:
	"""Whether the current user holds the dashboard role (desk methods keep their own checks)."""
	return DASHBOARD_ROLE in frappe.get_roles()


def ensure_dashboard_role_permissions() -> None:
	"""Grant LIVESTOCK_DASHBOARD_PERMISSIONS to DASHBOARD_ROLE, without clobbering.

	Idempotent; safe to run repeatedly. No-op unless awesome_dashboard is installed and
	the role exists (awesome owns both). Standard permissions are preserved because
	add_permission copies them into Custom DocPerm before the new rule is added.
	"""
	# attribute access on the frappe module (never a from-import) so tests can patch it
	if "awesome_dashboard" not in frappe.get_installed_apps():
		return
	if not frappe.db.exists("Role", DASHBOARD_ROLE):
		return
	from frappe.permissions import add_permission, update_permission_property

	for doctype, ptypes in LIVESTOCK_DASHBOARD_PERMISSIONS.items():
		for ptype in ptypes:
			existing = frappe.db.get_value(
				"Custom DocPerm",
				{"parent": doctype, "role": DASHBOARD_ROLE, "permlevel": 0},
				"name",
			)
			if not existing:
				add_permission(doctype, DASHBOARD_ROLE, ptype=ptype)
				continue
			if not frappe.db.get_value("Custom DocPerm", existing, ptype):
				update_permission_property(doctype, DASHBOARD_ROLE, 0, ptype, 1)

	# Outside any request transaction (install/migrate hooks) — commit the grant durably.
	frappe.db.commit()  # nosemgrep
