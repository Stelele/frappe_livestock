"""Livestock purchases from the erpnext-dashboard app (spec §12).

The chain mirrors awesome_dashboard's quick purchase (Purchase Order → Purchase Receipt → Purchase
Invoice → Cash Payment Entry), but every row lands where its batch is: chicks start a new batch when
the receipt is submitted (`birth.place_batch`), and feed and medicine go to the batch the row names,
or, on a purchase with chicks, to the batch those chicks start.

Every request is checked in full before anything is created, and the chain runs inside one
savepoint that is rolled back on any error, so a refused or failed call leaves nothing behind. The
request handler commits a successful POST, so these methods don't commit themselves.

Retries: the caller's `key` is stored on the Purchase Invoice (`livestock_request_key`); a repeat
returns the first call's names, rebuilt from that invoice's chain (`request_keys`).
"""

import math

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, today

from frappe_livestock.api.dashboard import _date_arg
from frappe_livestock.livestock import birth, housing, prices, purchases, request_keys
from frappe_livestock.livestock.dashboard_role import has_dashboard_role
from frappe_livestock.livestock.purchases import chain_result

ROLES = {"Purchase Manager", "System Manager"}
CHAIN_DOCTYPES = ("Purchase Order", "Purchase Receipt", "Purchase Invoice", "Payment Entry")
# Purchase Order: Purchase Manager; Purchase Receipt: Stock User; Purchase Invoice and Payment Entry:
# Accounts User; reading the batch a feed row names: Projects User; placing or cancelling chicks
# (ERPNext's Production Plan checks read access on itself): Manufacturing User
NEEDED_ROLES = (
	"Purchase Manager, Stock User, Accounts User and Projects User (and Manufacturing User for chicks)"
)
CREATE = "create_livestock_purchase"
AMEND = "amend_livestock_purchase"
ACTIVE = purchases.ACTIVE


def _require_roles() -> None:
	"""The dashboard role may call every dashboard purchase method (the desk keeps its own checks)."""
	if has_dashboard_role():
		return
	if not ROLES.intersection(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)


def _require_chain_rights(*ptypes: str, chicks: bool = False) -> None:
	"""Refuse up front, not halfway through the chain, when the user can't post every document.

	Called first without `chicks`, then again once the request shows it places or cancels a batch.
	"""
	missing = [dt for dt in CHAIN_DOCTYPES if not all(frappe.has_permission(dt, p) for p in ptypes)]
	if chicks and not frappe.has_permission("Production Plan", "read"):
		missing.append("Production Plan")
	if missing:
		frappe.throw(
			_("A livestock purchase needs the right to {0} {1}: give the user the roles {2}").format(
				"/".join(ptypes), ", ".join(missing), NEEDED_ROLES
			),
			frappe.PermissionError,
		)


def _require_company(company: str) -> None:
	if not company or not frappe.db.exists("Company", company):
		frappe.throw(_("Company {0} does not exist").format(company or ""))
	frappe.has_permission("Company", "read", company, throw=True)


def _require_supplier_currency(company: str, supplier: str) -> None:
	"""The chain keeps the company's currency: a foreign-currency supplier would mispost the cash."""
	company_currency = frappe.get_cached_value("Company", company, "default_currency")
	currency = frappe.get_cached_value("Supplier", supplier, "default_currency")
	if currency and currency != company_currency:
		frappe.throw(
			_("Supplier {0} is paid in {1}; livestock purchases from the dashboard need {2}").format(
				supplier, currency, company_currency
			)
		)


# ---------------------------------------------------------------- checks (nothing is written)


def _number(value, label: str, item_code: str) -> float:
	number = None
	if not isinstance(value, bool):
		try:
			number = float(value)
		except (TypeError, ValueError):  # fmt: skip
			pass
	if number is None or not math.isfinite(number):
		frappe.throw(_("{0} for {1} must be a number").format(label, item_code))
	return number


def _rows(items) -> list[dict]:
	if isinstance(items, str):
		items = frappe.parse_json(items)
	if not items or not isinstance(items, list):
		frappe.throw(_("At least one item is required"))
	rows = []
	for idx, item in enumerate(items, start=1):
		if not isinstance(item, dict) or not item.get("item_code"):
			frappe.throw(_("Row {0}: an item_code is required").format(idx))
		item_code = item["item_code"]
		if not frappe.db.exists("Item", item_code):
			frappe.throw(_("Item {0} does not exist").format(item_code))
		qty = _number(item.get("qty"), _("Quantity"), item_code)
		rate = _number(item.get("rate"), _("Rate"), item_code)
		if qty <= 0:
			frappe.throw(_("Quantity for {0} must be more than 0").format(item_code))
		if rate < 0:
			frappe.throw(_("Rate for {0} must be 0 or more").format(item_code))
		template = birth.template_for_stocking_item(item_code)
		if template:
			kind = "chicks"
		elif purchases.is_input_item_any(item_code):
			kind = "input"
		else:
			frappe.throw(_("{0} is not a livestock item: use a general purchase for {0}").format(item_code))
		rows.append(
			{
				"idx": idx,
				"item_code": item_code,
				"qty": qty,
				"rate": rate,
				"batch": item.get("batch") or None,
				"kind": kind,
				"template": template,
			}
		)
	return rows


def _check_chicks(row: dict, company: str, freeing_slot: str | None, on: str) -> None:
	if row["batch"]:
		frappe.throw(_("Row {0}: chicks start a new batch, so they can't name one").format(row["idx"]))
	if flt(row["qty"]) != cint(row["qty"]):
		frappe.throw(_("Chicks must be a whole number"))
	template = frappe.get_cached_doc("Livestock Template", row["template"])
	# a template of another company's farm (the lookup already filters by selling warehouse company)
	if frappe.db.get_value("Warehouse", template.selling_warehouse, "company") != company:
		frappe.throw(
			_("Chick item {0} belongs to another company, not {1}").format(row["item_code"], company)
		)
	role = template.stages[0].house_role
	# an amend frees its own batch's side before placing the new one; the check is date-aware so it
	# agrees with the dated refusal `birth.place_batch` makes at submit
	if not housing.free_slot(role, company, on_date=on) and freeing_slot not in housing.slots_for_role(
		role, company
	):
		housing.pick_free_slot(role, company, on_date=on)  # throws the desk's "No free slot" message


def _check_batch_row(row: dict, company: str, on) -> None:
	batch = row["batch"]
	if not batch:
		frappe.throw(
			_("Row {0}: {1} needs a batch (or chicks on this purchase to start one)").format(
				row["idx"], row["item_code"]
			)
		)
	info = frappe.db.get_value(
		"Project",
		batch,
		[
			"company",
			"livestock_template",
			"livestock_status",
			"livestock_placement_date",
			"livestock_ended_on",
		],
		as_dict=True,
	)
	if (
		not info
		or not info.livestock_template
		or info.company != company
		or info.livestock_status not in ACTIVE
	):
		frappe.throw(_("{0} is not an active batch of {1}").format(batch, company))
	frappe.has_permission("Project", "read", batch, throw=True)
	if not purchases.is_input_item(row["item_code"], info.livestock_template):
		frappe.throw(_("{0} is not an input of batch {1}").format(row["item_code"], batch))
	if getdate(on) < getdate(info.livestock_placement_date) or (
		info.livestock_ended_on and getdate(on) > getdate(info.livestock_ended_on)
	):
		frappe.throw(_("{0} was not on the farm on {1}").format(batch, on))


def _plan(
	company,
	supplier,
	items,
	invoice_number=None,
	invoice_date=None,
	amended_from: str | None = None,
	freeing_slot: str | None = None,
	cancelling_batch: str | None = None,
) -> dict:
	"""The checked request: every refusal happens here, before any document exists."""
	_require_company(company)
	if not supplier or not frappe.db.exists("Supplier", supplier):
		frappe.throw(_("Supplier {0} does not exist").format(supplier or ""))
	_require_supplier_currency(company, supplier)
	on = str(_date_arg(invoice_date, _("Invoice date"))) if invoice_date else today()
	if getdate(on) > getdate(today()):
		frappe.throw(_("The invoice date {0} is in the future").format(on))
	rows = _rows(items)

	chicks = [row for row in rows if row["kind"] == "chicks"]
	if len(chicks) > 1:
		frappe.throw(_("A livestock purchase can have only one chick row: it starts one batch"))
	for row in rows:
		if row["kind"] == "chicks":
			_check_chicks(row, company, freeing_slot, on)
		elif chicks:
			template = chicks[0]["template"]
			if row["batch"]:
				frappe.throw(
					_("Row {0}: {1} goes to the new batch these chicks start: leave its batch empty").format(
						row["idx"], row["item_code"]
					)
				)
			if not purchases.is_input_item(row["item_code"], template):
				frappe.throw(_("{0} is not an input of {1}").format(row["item_code"], template))
		else:
			if cancelling_batch and row["batch"] == cancelling_batch:
				frappe.throw(
					_(
						"Row {0}: {1} is the batch this purchase's chicks started, and amending the purchase cancels it"
					).format(row["idx"], cancelling_batch)
				)
			_check_batch_row(row, company, on)

	if invoice_number:
		existing = frappe.db.get_value(
			"Purchase Invoice", {"bill_no": invoice_number, "supplier": supplier, "docstatus": 1}, "name"
		)
		if existing and existing != amended_from:
			frappe.throw(
				_("Invoice number {0} is already on purchase {1} from {2}").format(
					invoice_number, existing, supplier
				)
			)
	return {
		"company": company,
		"supplier": supplier,
		"on": on,
		"invoice_number": invoice_number or None,
		"rows": rows,
	}


def _has_chicks(plan: dict) -> bool:
	return any(row["kind"] == "chicks" for row in plan["rows"])


def _livestock_invoice(purchase_invoice: str):
	if not purchase_invoice or not frappe.db.exists("Purchase Invoice", purchase_invoice):
		frappe.throw(_("Purchase Invoice {0} does not exist").format(purchase_invoice or ""))
	pi = frappe.db.get_value(
		"Purchase Invoice",
		purchase_invoice,
		["name", "company", "docstatus", "livestock_purchase"],
		as_dict=True,
	)
	if not pi.livestock_purchase:
		frappe.throw(_("{0}: this is a general purchase").format(purchase_invoice))
	if pi.docstatus != 1:
		frappe.throw(_("Purchase Invoice {0} is not submitted").format(purchase_invoice))
	return pi


def _check_cancellable(chain: dict) -> None:
	"""Refuse before anything is cancelled when the chicks' batch has started its life."""
	receipt = frappe.get_doc("Purchase Receipt", chain["purchase_receipt"])
	birth.before_receipt_cancel(receipt)  # the desk's rule: no stage stock entries
	batch = chain["batch"]
	if not batch:
		return
	cards = frappe.get_all(
		"Job Card", filters={"project": batch, "docstatus": ["<", 2]}, fields=["name", "docstatus"]
	)
	if any(card.docstatus == 1 for card in cards) or (
		cards
		and frappe.db.exists(
			"Livestock Mortality Log",
			{"parenttype": "Job Card", "parent": ["in", [card.name for card in cards]]},
		)
	):
		frappe.throw(
			_(
				"Batch {0} already has deaths or closed weeks logged: this purchase can no longer change"
			).format(batch)
		)


# ---------------------------------------------------------------- the chain


def _atomic(build):
	"""Run `build` in a savepoint: any error undoes everything it wrote."""
	savepoint = "livestock_purchase"
	frappe.db.savepoint(savepoint)
	try:
		result = build()
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		raise
	frappe.db.release_savepoint(savepoint)
	return result


def _submit(doc):
	doc.flags.livestock_purchase = True
	doc.insert()
	doc.submit()
	return doc


def _new_batch_slot(plan) -> str | None:
	"""The side the chicks will be placed in: the receipt claims it, but the order must name it.

	ERPNext wants a warehouse on every stock row of a Purchase Order, and a site may have no default
	to fill one in. On an amend the old chain is cancelled by now, so its side is free again.
	"""
	chicks = next((row for row in plan["rows"] if row["kind"] == "chicks"), None)
	if not chicks:
		return None
	tpl = frappe.get_cached_doc("Livestock Template", chicks["template"])
	return housing.pick_free_slot(tpl.stages[0].house_role, plan["company"], on_date=plan["on"])


def _purchase_order(plan):
	slot = _new_batch_slot(plan)
	return _submit(
		frappe.get_doc(
			{
				"doctype": "Purchase Order",
				"company": plan["company"],
				"supplier": plan["supplier"],
				"transaction_date": plan["on"],
				"schedule_date": plan["on"],
				"items": [
					{
						"item_code": row["item_code"],
						"qty": row["qty"],
						"rate": row["rate"],
						"schedule_date": plan["on"],
						# chick rows and inputs of a new batch have none yet: the receipt places them
						"project": row["batch"],
						# a named batch's rows are routed to its location by `route_input_rows`
						"warehouse": None if row["batch"] else slot,
					}
					for row in plan["rows"]
				],
			}
		)
	)


def _purchase_receipt(po, on):
	return _submit(
		frappe.get_doc(
			{
				"doctype": "Purchase Receipt",
				"company": po.company,
				"supplier": po.supplier,
				"posting_date": on,
				"set_posting_time": 1,
				"items": [
					{
						"item_code": item.item_code,
						"qty": item.qty,
						"rate": item.rate,
						"warehouse": item.warehouse,
						"project": item.project,
						"purchase_order": po.name,
						"purchase_order_item": item.name,
					}
					for item in po.items
				],
			}
		)
	)


def _purchase_invoice(pr, plan, key, amended_from=None):
	return _submit(
		frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"company": pr.company,
				"supplier": pr.supplier,
				"posting_date": plan["on"],
				"set_posting_time": 1,
				"bill_date": plan["on"],
				"bill_no": plan["invoice_number"],
				"update_stock": 0,
				"livestock_purchase": 1,
				"livestock_request_key": key,
				"amended_from": amended_from,
				"items": [
					{
						"item_code": item.item_code,
						"qty": item.qty,
						"rate": item.rate,
						"warehouse": item.warehouse,
						"project": item.project,
						"purchase_order": item.purchase_order,
						"po_detail": item.purchase_order_item,
						"purchase_receipt": pr.name,
						"pr_detail": item.name,
					}
					for item in pr.items
				],
			}
		)
	)


def _default_account(company: str, field: str, account_type: str) -> str:
	account = frappe.db.get_value("Company", company, field) or frappe.db.get_value(
		"Account", {"company": company, "account_type": account_type, "is_group": 0}, "name"
	)
	if not account:
		frappe.throw(_("No default {0} account found for company {1}").format(account_type, company))
	return account


def _payment_entry(pi, on):
	"""Paid in cash, as awesome_dashboard's `_create_payment_entry`."""
	if not frappe.db.exists("Mode of Payment", "Cash"):
		frappe.throw(_("Mode of Payment 'Cash' does not exist. Please create it first."))
	return _submit(
		frappe.get_doc(
			{
				"doctype": "Payment Entry",
				"company": pi.company,
				"payment_type": "Pay",
				"party_type": "Supplier",
				"party": pi.supplier,
				"party_name": frappe.db.get_value("Supplier", pi.supplier, "supplier_name") or pi.supplier,
				"posting_date": on,
				"mode_of_payment": "Cash",
				"paid_from": _default_account(pi.company, "default_cash_account", "Cash"),
				"paid_to": _default_account(pi.company, "default_payable_account", "Payable"),
				"paid_amount": pi.grand_total,
				"received_amount": pi.grand_total,
				"reference_no": pi.bill_no or pi.name,
				"reference_date": pi.bill_date,
				"references": [
					{
						"reference_doctype": "Purchase Invoice",
						"reference_name": pi.name,
						"total_amount": pi.grand_total,
						"outstanding_amount": pi.outstanding_amount,
						"allocated_amount": pi.grand_total,
						"exchange_rate": 1,
					}
				],
			}
		)
	)


def _build_chain(plan: dict, key: str, amended_from: str | None = None) -> dict:
	po = _purchase_order(plan)
	pr = _purchase_receipt(po, plan["on"])
	pi = _purchase_invoice(pr, plan, key, amended_from)
	if pi.currency != pi.company_currency:
		# backstop: the submitted PI tells us what it really posts in; the savepoint rolls it back
		frappe.throw(
			_("Supplier {0} is paid in {1}; livestock purchases from the dashboard need {2}").format(
				pi.supplier, pi.currency, pi.company_currency
			)
		)
	_payment_entry(pi, plan["on"])
	_save_buying_rates(plan["rows"])
	return chain_result(pi.name)


def _save_buying_rates(rows: list[dict]) -> None:
	"""Each paid row's rate becomes the item's buying price, as awesome_dashboard's purchase does.

	Inside the chain's savepoint, so a refused or failed purchase keeps the old price.
	"""
	price_list = prices.buying_price_list()
	for row in rows:
		if row["rate"] > 0:
			prices.set_rate(row["item_code"], price_list, row["rate"])


def _cancel_chain(chain: dict) -> list[str]:
	cancelled = []
	for doctype, field in (
		("Payment Entry", "payment_entry"),
		("Purchase Invoice", "purchase_invoice"),
		("Purchase Receipt", "purchase_receipt"),
		("Purchase Order", "purchase_order"),
	):
		name = chain[field]
		if name and frappe.db.get_value(doctype, name, "docstatus") == 1:
			frappe.get_doc(doctype, name).cancel()
			cancelled.append(name)
	return cancelled


# ---------------------------------------------------------------- methods


@frappe.whitelist(methods=["POST"])
def create_livestock_purchase(
	company: str,
	supplier: str,
	items: list | str,
	key: str,
	invoice_number: str | None = None,
	invoice_date: str | None = None,
) -> dict:
	"""Buy chicks, feed and medicine: returns the chain's names and the batch the chicks started."""
	_require_roles()
	_require_chain_rights("create", "submit")
	identity = {"company": company, "supplier": supplier, "amended_from": None}
	repeat = request_keys.check_key(key, CREATE, identity=identity)
	if repeat:
		return repeat
	plan = _plan(company, supplier, items, invoice_number, invoice_date)
	_require_chain_rights("create", "submit", chicks=_has_chicks(plan))
	return _atomic(lambda: _build_chain(plan, key.strip()))


@frappe.whitelist(methods=["POST"])
def cancel_livestock_purchase(purchase_invoice: str) -> dict:
	"""Cancel the chain newest first; refused once the chicks' batch has started its life."""
	_require_roles()
	_require_chain_rights("cancel")
	_livestock_invoice(purchase_invoice)
	chain = chain_result(purchase_invoice)
	_require_chain_rights("cancel", chicks=bool(chain["batch"]))
	_check_cancellable(chain)

	def cancel():
		# repeat inside the savepoint: a death logged since the pre-check is seen here too
		_check_cancellable(chain)
		return _cancel_chain(chain)

	return {"cancelled": _atomic(cancel)}


@frappe.whitelist(methods=["POST"])
def amend_livestock_purchase(
	purchase_invoice: str,
	company: str,
	supplier: str,
	items: list | str,
	key: str,
	invoice_number: str | None = None,
	invoice_date: str | None = None,
) -> dict:
	"""Cancel the chain and create its replacement in one transaction; a chick purchase gets a new batch."""
	_require_roles()
	_require_chain_rights("create", "submit", "cancel")
	identity = {"company": company, "supplier": supplier, "amended_from": purchase_invoice}
	repeat = request_keys.check_key(key, AMEND, identity=identity)
	if repeat:
		return repeat
	old = _livestock_invoice(purchase_invoice)
	if old.company != company:
		frappe.throw(_("{0} belongs to {1}, not {2}").format(purchase_invoice, old.company, company))
	chain = chain_result(purchase_invoice)
	freeing = chain["batch"] and frappe.db.get_value("Project", chain["batch"], "livestock_slot")
	plan = _plan(
		company, supplier, items, invoice_number, invoice_date, purchase_invoice, freeing, chain["batch"]
	)
	_require_chain_rights("create", "submit", "cancel", chicks=_has_chicks(plan) or bool(chain["batch"]))
	_check_cancellable(chain)

	def amend():
		# repeat inside the savepoint: a death logged since the pre-check is seen here too
		_check_cancellable(chain)
		_cancel_chain(chain)
		return _build_chain(plan, key.strip(), amended_from=purchase_invoice)

	return _atomic(amend)


@frappe.whitelist(methods=["GET"])
def livestock_purchase_items(company: str) -> list[dict]:
	"""Items a livestock purchase may carry: each template's chicks, and its input groups' items.

	An input item shared by several templates is listed once, with `template` null. `buying_rate`
	is the item's current buying price (null when it has none), for the form to start from.
	"""
	_require_roles()
	_require_company(company)
	templates = [
		t
		for t in frappe.get_all("Livestock Template", fields=["name", "stocking_item", "selling_warehouse"])
		if frappe.db.get_value("Warehouse", t.selling_warehouse, "company") == company
	]
	if not templates:
		return []
	groups = {}
	for row in frappe.get_all(
		"Livestock Input Group",
		filters={"parenttype": "Livestock Template", "parent": ["in", [t.name for t in templates]]},
		fields=["parent", "item_group"],
	):
		groups.setdefault(row.item_group, set()).add(row.parent)
	chick_items = {t.stocking_item: t.name for t in templates}
	items = frappe.get_all(
		"Item",
		filters={"disabled": 0, "has_variants": 0},
		or_filters={"name": ["in", list(chick_items)], "item_group": ["in", list(groups) or [""]]},
		fields=["name", "item_name", "item_group", "stock_uom"],
		order_by="item_name, name",
	)
	price_list = prices.buying_price_list()
	result = []
	for item in items:
		if item.name in chick_items:
			kind, template = "chicks", chick_items[item.name]
		else:
			owners = groups[item.item_group]
			kind, template = "input", next(iter(owners)) if len(owners) == 1 else None
		result.append(
			{
				"item_code": item.name,
				"item_name": item.item_name,
				"kind": kind,
				"template": template,
				"stock_uom": item.stock_uom,
				"buying_rate": prices.get_rate(item.name, price_list),
			}
		)
	return result


@frappe.whitelist(methods=["GET"])
def purchase_batches(company: str) -> list[dict]:
	"""Active batches for the per-row batch picker: the desk picker's data."""
	_require_roles()
	_require_company(company)
	return [
		{"batch": row["project"], "week": row["week"], "location": row["location"], "label": row["label"]}
		for row in purchases.active_batches(company)
		if frappe.has_permission("Project", "read", row["project"])
	]
