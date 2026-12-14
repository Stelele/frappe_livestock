"""Item prices the dashboard reads and writes.

The price lists are the ones awesome_dashboard's general purchase uses: Buying Settings' and
Selling Settings' defaults, or ERPNext's standard lists when those are empty. A price here is the
list's general price for the item (no customer or supplier), as the purchase forms and the till see it.
"""

import frappe
from frappe.utils import flt


def buying_price_list() -> str:
	return frappe.db.get_single_value("Buying Settings", "buying_price_list") or "Standard Buying"


def selling_price_list() -> str:
	return frappe.db.get_single_value("Selling Settings", "selling_price_list") or "Standard Selling"


def _general(item_code: str, price_list: str) -> dict:
	return {
		"item_code": item_code,
		"price_list": price_list,
		"customer": ["is", "not set"],
		"supplier": ["is", "not set"],
	}


def get_rate(item_code: str, price_list: str) -> float | None:
	rate = frappe.db.get_value("Item Price", _general(item_code, price_list), "price_list_rate")
	return None if rate is None else flt(rate)


def set_rate(item_code: str, price_list: str, rate: float) -> None:
	"""Create or update the item's general price on the list.

	Callers check who may set it: the purchase that paid this rate, or the bird-price method.
	"""
	# lock the price row so two writers update it one after the other; ERPNext's own duplicate
	# check refuses a second general price for the item when both find none
	name = frappe.db.get_value("Item Price", _general(item_code, price_list), "name", for_update=True)
	if name:
		doc = frappe.get_doc("Item Price", name)
		if flt(doc.price_list_rate) == flt(rate):
			return
		doc.price_list_rate = rate
		doc.save(ignore_permissions=True)
		return
	frappe.get_doc(
		{"doctype": "Item Price", "item_code": item_code, "price_list": price_list, "price_list_rate": rate}
	).insert(ignore_permissions=True)
