import erpnext
import frappe

from frappe_livestock.livestock.dashboard_role import ensure_dashboard_role_permissions


def after_install():
	set_defaults()
	ensure_dashboard_role_permissions()


def after_migrate():
	set_defaults()
	ensure_workstations()
	ensure_dashboard_role_permissions()


def ensure_workstations():
	from frappe_livestock.livestock.housing import ensure_all_slot_workstations

	company = frappe.db.get_single_value("Livestock Settings", "company") or erpnext.get_default_company()
	if company:
		ensure_all_slot_workstations(company)


def set_defaults():
	frappe.db.set_single_value("Manufacturing Settings", "disable_capacity_planning", 1)
	show_purchase_row_project()

	from frappe_livestock.livestock.reminders import seed_reminder_days

	seed_reminder_days()

	if not frappe.db.get_single_value("Livestock Settings", "company"):
		company = erpnext.get_default_company() or frappe.defaults.get_global_default("company")
		if company:
			frappe.db.set_single_value("Livestock Settings", "company", company)


def show_purchase_row_project():
	"""Feed rows pick their batch in Project, which sits in the accounting dimensions section:
	ERPNext hides that section until accounting dimensions are switched on."""
	if frappe.db.get_single_value("Accounts Settings", "enable_accounting_dimensions"):
		return
	from erpnext.accounts.doctype.accounts_settings.accounts_settings import (
		toggle_accounting_dimension_sections,
	)

	# unhide first: the flag only says the sections are shown once they are
	toggle_accounting_dimension_sections(hide=False)
	frappe.db.set_single_value("Accounts Settings", "enable_accounting_dimensions", 1)
	frappe.clear_cache()
