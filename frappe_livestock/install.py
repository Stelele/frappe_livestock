import erpnext
import frappe


def after_install():
	set_defaults()


def after_migrate():
	set_defaults()
	ensure_workstations()


def ensure_workstations():
	from frappe_livestock.livestock.housing import ensure_all_slot_workstations

	company = frappe.db.get_single_value("Livestock Settings", "company") or erpnext.get_default_company()
	if company:
		ensure_all_slot_workstations(company)


def set_defaults():
	frappe.db.set_single_value("Manufacturing Settings", "disable_capacity_planning", 1)

	from frappe_livestock.livestock.reminders import seed_reminder_days

	seed_reminder_days()

	if not frappe.db.get_single_value("Livestock Settings", "company"):
		company = erpnext.get_default_company() or frappe.defaults.get_global_default("company")
		if company:
			frappe.db.set_single_value("Livestock Settings", "company", company)
