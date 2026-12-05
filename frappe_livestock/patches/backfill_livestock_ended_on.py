import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_field


def execute():
	"""Give every Completed batch the date of its last sale or death, so date-range reports can place it."""
	# fixtures (and so the Custom Field) sync after patches run, so make sure the column exists first
	create_custom_field(
		"Project",
		{
			"fieldname": "livestock_ended_on",
			"fieldtype": "Date",
			"label": "Livestock Ended On",
			"insert_after": "livestock_receipt",
			"read_only": 1,
			"module": "Frappe Livestock",
		},
	)
	for project in frappe.get_all(
		"Project",
		filters={"livestock_status": "Completed", "livestock_ended_on": ["is", "not set"]},
		pluck="name",
	):
		dates = []
		for doctype in ("Sales Invoice", "POS Invoice"):
			dates += frappe.db.sql_list(
				f"""
				select max(inv.posting_date) from `tab{doctype}` inv
				join `tab{doctype} Item` item on item.parent = inv.name
				where item.project = %s and inv.docstatus = 1
				""",
				project,
			)
		dates += frappe.get_all(
			"Stock Entry",
			filters={"project": project, "purpose": "Material Issue", "docstatus": 1},
			pluck="posting_date",
		)
		dates = [d for d in dates if d]
		if dates:
			frappe.db.set_value("Project", project, "livestock_ended_on", max(dates), update_modified=False)
