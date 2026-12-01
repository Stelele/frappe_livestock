from frappe.model.document import Document

from frappe_livestock.livestock.template import sync_template, validate_stages


class LivestockTemplate(Document):
	def validate(self):
		validate_stages(self)

	def on_update(self):
		sync_template(self)
