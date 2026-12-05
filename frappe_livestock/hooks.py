app_name = "frappe_livestock"
app_title = "Frappe Livestock"
app_publisher = "Gift Mugweni"
app_description = "A simple module to make managing livestock easier"
app_email = "giftmugweni@gmail.com"
app_license = "mit"

# Apps
# ------------------

required_apps = ["erpnext"]

# Each item in the list will be shown as an app in the apps page
add_to_apps_screen = [
	{
		"name": "frappe_livestock",
		"title": "Frappe Livestock",
		"route": "/app/livestock",
	}
]

fixtures = [{"dt": "Custom Field", "filters": [["fieldname", "like", "livestock_%"]]}]

after_install = "frappe_livestock.install.after_install"
after_migrate = "frappe_livestock.install.after_migrate"

app_include_css = "livestock.bundle.css"

doctype_js = {
	"Project": "public/js/project_livestock.js",
	"Job Card": "public/js/job_card_livestock.js",
	"Purchase Order": "public/js/purchase_livestock.js",
	"Purchase Receipt": "public/js/purchase_livestock.js",
	"Purchase Invoice": "public/js/purchase_livestock.js",
}
doc_events = {
	"Warehouse": {
		"on_update": "frappe_livestock.livestock.housing.ensure_slot_workstation",
	},
	"Job Card": {
		"before_insert": "frappe_livestock.livestock.week_cards.populate_card",
		"before_validate": "frappe_livestock.livestock.week_cards.fill_log_on_submit",
		"validate": "frappe_livestock.livestock.week_cards.validate_mortality",
		"on_submit": "frappe_livestock.livestock.week_cards.hand_on_survivors",
	},
	"Stock Entry": {
		"before_insert": "frappe_livestock.livestock.request_keys.clear_amended_key",
		"before_cancel": "frappe_livestock.livestock.stage_change.refuse_stage_cancel",
	},
	"POS Invoice": {
		"validate": "frappe_livestock.livestock.selling.stamp_project",
		"on_submit": "frappe_livestock.livestock.selling.check_sell_out",
	},
	"Sales Invoice": {
		"validate": "frappe_livestock.livestock.selling.stamp_project",
		"on_submit": "frappe_livestock.livestock.selling.check_sell_out",
	},
	# before_validate: the row's warehouse is still the user's, before ERPNext fills item defaults
	"Purchase Order": {"before_validate": "frappe_livestock.livestock.purchases.route_input_rows"},
	"Purchase Invoice": {
		"before_validate": "frappe_livestock.livestock.purchases.route_input_rows",
		"validate": "frappe_livestock.livestock.purchases.refuse_unlinked_amend",
	},
	"Purchase Receipt": {
		"before_validate": "frappe_livestock.livestock.purchases.route_input_rows",
		"validate": "frappe_livestock.livestock.birth.prepare_receipt",
		"before_submit": "frappe_livestock.livestock.birth.place_batch",
		"on_submit": "frappe_livestock.livestock.birth.on_receipt_submit",
		"before_cancel": "frappe_livestock.livestock.birth.before_receipt_cancel",
		"on_cancel": "frappe_livestock.livestock.birth.on_receipt_cancel",
	},
}

extend_bootinfo = "frappe_livestock.api.batch.livestock_ui"

scheduler_events = {"daily": ["frappe_livestock.livestock.scheduler.daily"]}
