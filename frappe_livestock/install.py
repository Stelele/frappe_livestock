import erpnext
import frappe


def after_install():
	set_defaults()


def after_migrate():
	set_defaults()


def set_defaults():
	frappe.db.set_single_value("Manufacturing Settings", "disable_capacity_planning", 1)

	if not frappe.db.get_single_value("Livestock Settings", "company"):
		company = erpnext.get_default_company() or frappe.defaults.get_global_default("company")
		if company:
			frappe.db.set_single_value("Livestock Settings", "company", company)
