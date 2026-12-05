import erpnext
import frappe
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.livestock import stage_change


def _company():
	company = erpnext.get_default_company() or frappe.defaults.get_global_default("company")
	if company:
		return company
	# the test bootstrap sets no default company, so fall back to its standard one
	if frappe.db.exists("Company", "_Test Company"):
		return "_Test Company"
	company = frappe.db.get_value("Company", {}, "name")
	if not company:
		raise AssertionError("livestock factories need at least one Company on the test site")
	return company


def _ensure(doctype, name, **values):
	if frappe.db.exists(doctype, name):
		return name
	doc = frappe.get_doc({"doctype": doctype, **values})
	doc.insert(ignore_permissions=True)
	return doc.name


def _item_group(name):
	return _ensure("Item Group", name, item_group_name=name, parent_item_group="All Item Groups")


def _item(name, item_group="All Item Groups", has_batch_no=0):
	return _ensure(
		"Item",
		name,
		item_code=name,
		item_name=name,
		item_group=item_group,
		stock_uom="Nos",
		is_stock_item=1,
		has_batch_no=has_batch_no,
		create_new_batch=1 if has_batch_no else 0,
	)


def _warehouse(name, company, parent=None, is_group=0):
	existing = frappe.db.get_value("Warehouse", {"warehouse_name": name, "company": company})
	if existing:
		return existing
	doc = frappe.get_doc(
		{
			"doctype": "Warehouse",
			"warehouse_name": name,
			"company": company,
			"parent_warehouse": parent,
			"is_group": is_group,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def make_broiler_setup() -> dict:
	"""Idempotently build a broiler template with its items, house roles, warehouses and supplier."""
	company = _company()

	feed_group = _item_group("T-Feed Group")
	medicine_group = _item_group("T-Medicine Group")
	for name in ("T-Day-Old Chick", "T-Broiler Grower", "T-Broiler"):
		_item(name, has_batch_no=1)
	feed_item = _item("T-Feed", feed_group)
	medicine_item = _item("T-Medicine", medicine_group)

	supplier_group = _ensure(
		"Supplier Group",
		"T-Supplier Group",
		supplier_group_name="T-Supplier Group",
		parent_supplier_group="All Supplier Groups",
	)
	supplier = _ensure("Supplier", "T-Supplier", supplier_name="T-Supplier", supplier_group=supplier_group)

	for role in ("T-Brooder", "T-Grow House"):
		_ensure("Livestock House Role", role, role_name=role)

	brooder_group = _warehouse("T-Brooder House", company, is_group=1)
	grow_group = _warehouse("T-Grow House", company, is_group=1)
	for group, role in ((brooder_group, "T-Brooder"), (grow_group, "T-Grow House")):
		frappe.db.set_value("Warehouse", group, "livestock_house_role", role)
	brooder_slots = [_warehouse(s, company, brooder_group) for s in ("T-Brooder Side A", "T-Brooder Side B")]
	grow_slots = [_warehouse(s, company, grow_group) for s in ("T-Grow Side A", "T-Grow Side B")]

	selling_warehouse = _warehouse("T-Shop", company)

	template = "T-Broiler"
	if not frappe.db.exists("Livestock Template", template):
		frappe.get_doc(
			{
				"doctype": "Livestock Template",
				"template_name": template,
				"batch_prefix": "T-BRL",
				"stocking_item": "T-Day-Old Chick",
				"selling_warehouse": selling_warehouse,
				"input_item_groups": [{"item_group": feed_group}, {"item_group": medicine_group}],
				"stages": [
					{
						"stage_item": "T-Broiler Grower",
						"from_item": "T-Day-Old Chick",
						"start_week": 1,
						"end_week": 4,
						"house_role": "T-Brooder",
					},
					{
						"stage_item": "T-Broiler",
						"from_item": "T-Broiler Grower",
						"start_week": 5,
						"end_week": 7,
						"house_role": "T-Grow House",
					},
				],
				"week_tasks": [
					{"week": 2, "task": "Vaccinate Gumboro"},
					{"week": 1, "task": "Check brooder temp"},
				],
			}
		).insert(ignore_permissions=True)

	return {
		"template": template,
		"company": company,
		"supplier": supplier,
		"brooder_slots": brooder_slots,
		"grow_slots": grow_slots,
		"selling_warehouse": selling_warehouse,
		"feed_item": feed_item,
		"medicine_item": medicine_item,
	}


def make_three_stage_setup() -> dict:
	"""The broiler setup plus a three-stage template of its own (weeks 1-2, 3-4, 5-6)."""
	setup = make_broiler_setup()
	for name in ("T-Tri Chick", "T-Tri Starter", "T-Tri Grower", "T-Tri Bird"):
		_item(name, has_batch_no=1)
	template = "T-Tri"
	if not frappe.db.exists("Livestock Template", template):
		frappe.get_doc(
			{
				"doctype": "Livestock Template",
				"template_name": template,
				"batch_prefix": "T-TRI",
				"stocking_item": "T-Tri Chick",
				"selling_warehouse": setup["selling_warehouse"],
				"input_item_groups": [{"item_group": "T-Feed Group"}],
				"stages": [
					{
						"stage_item": "T-Tri Starter",
						"from_item": "T-Tri Chick",
						"start_week": 1,
						"end_week": 2,
						"house_role": "T-Brooder",
					},
					{
						"stage_item": "T-Tri Grower",
						"from_item": "T-Tri Starter",
						"start_week": 3,
						"end_week": 4,
						"house_role": "T-Grow House",
					},
					{
						"stage_item": "T-Tri Bird",
						"from_item": "T-Tri Grower",
						"start_week": 5,
						"end_week": 6,
						"house_role": "T-Brooder",
					},
				],
			}
		).insert(ignore_permissions=True)
	return {**setup, "template": template}


OTHER_COMPANY = "_Test Company 1"


def other_company() -> str:
	"""A second company on the site (ERPNext's test bootstrap makes `_Test Company 1`; made if missing)."""
	if not frappe.db.exists("Company", OTHER_COMPANY):
		main = frappe.get_cached_doc("Company", _company())
		frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": OTHER_COMPANY,
				"abbr": "_TC1",
				"country": main.country,
				"default_currency": main.default_currency,
				"chart_of_accounts": "Standard",
			}
		).insert(ignore_permissions=True)
	return OTHER_COMPANY


def bare_batch(
	name: str,
	placement_date: str,
	status: str = "Growing",
	ended_on: str | None = None,
	company: str | None = None,
	qty: int = 100,
) -> str:
	"""A batch Project with only its livestock fields (no receipt, stays or stock); returns its name."""
	existing = frappe.db.get_value("Project", {"project_name": name, "company": company or _company()})
	if existing:
		frappe.db.set_value(
			"Project",
			existing,
			{"livestock_status": status, "livestock_ended_on": ended_on},
			update_modified=False,
		)
		return existing
	doc = frappe.get_doc(
		{
			"doctype": "Project",
			"project_name": name,
			"company": company or _company(),
			"livestock_template": make_broiler_setup()["template"],
			"livestock_placement_date": placement_date,
			"livestock_placed_qty": qty,
			"livestock_status": status,
			"livestock_stage_idx": 0,
			"livestock_ended_on": ended_on,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def receive_chicks(qty: int, posting_date: str, rate: float = 1.0, item_code: str = "T-Day-Old Chick") -> str:
	"""Submit a Purchase Receipt of a template's stocking item (the broiler's by default); returns its name."""
	setup = make_broiler_setup()
	doc = frappe.get_doc(
		{
			"doctype": "Purchase Receipt",
			"company": setup["company"],
			"supplier": setup["supplier"],
			"posting_date": posting_date,
			"set_posting_time": 1,
			"items": [{"item_code": item_code, "qty": qty, "rate": rate}],
		}
	)
	doc.insert(ignore_permissions=True)
	doc.submit()
	return doc.name


def run_to_selling(qty: int, placement_date: str, grow_on: str, sell_on: str) -> str:
	"""Receive `qty` chicks and confirm both stage moves, so the batch is Selling; returns its code.

	The confirms run with time frozen at their dates (ERPNext rejects future posting dates).
	"""
	receipt = receive_chicks(qty, placement_date)
	code = frappe.db.get_value(
		"Purchase Receipt Item", {"parent": receipt, "project": ["is", "set"]}, "project"
	)
	for on in (grow_on, sell_on):
		with freeze_time(f"{on} 12:00:00"):
			stage_change.confirm(code, on)
	return code


def _demo_png(size: int = 96) -> bytes:
	"""A small gradient PNG standing in for a week-card photo."""
	import struct
	import zlib

	rows = b"".join(
		b"\x00" + b"".join(bytes((200 - y, 160 + x // 2, 90 + y // 2)) for x in range(size))
		for y in range(size)
	)

	def chunk(kind, data):
		return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

	header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
	return (
		b"\x89PNG\r\n\x1a\n"
		+ chunk(b"IHDR", header)
		+ chunk(b"IDAT", zlib.compress(rows))
		+ chunk(b"IEND", b"")
	)


DEMO_COMPANY_KEY = "livestock_demo_previous_company"


def demo_batch() -> dict:
	"""Demo data for the UI review (never called by tests; commits).

	One Selling batch with some sales, and one Growing batch in week 4 with ticked tasks, deaths,
	a photo, feed in its slot and its move to the grow house due today (2026-12-02).
	"""
	from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

	from frappe_livestock.livestock import housing
	from frappe_livestock.livestock.week_cards import close_card

	setup = make_broiler_setup()
	# remember the site's own setting once, so clear_demo_batch can put it back
	if frappe.defaults.get_global_default(DEMO_COMPANY_KEY) is None:
		previous = frappe.db.get_single_value("Livestock Settings", "company")
		frappe.defaults.set_global_default(DEMO_COMPANY_KEY, previous or "")
	frappe.db.set_single_value("Livestock Settings", "company", setup["company"])
	housing.ensure_all_slot_workstations(setup["company"])
	selling_code, growing_code = "T-BRL-2026-10-01", "T-BRL-2026-11-05"

	if not frappe.db.exists("Project", selling_code):
		run_to_selling(300, "2026-10-01", "2026-10-29", "2026-11-19")
		with freeze_time("2026-11-25 12:00:00"):
			si = create_sales_invoice(
				company=setup["company"],
				item_code="T-Broiler",
				qty=120,
				rate=6,
				warehouse=setup["selling_warehouse"],
				update_stock=1,
				posting_date="2026-11-25",
				do_not_save=True,
			)
			si.insert(ignore_permissions=True)
			si.submit()

	if not frappe.db.exists("Project", growing_code):
		receive_chicks(500, "2026-11-05", rate=0.8)
		feed = frappe.get_doc(
			{
				"doctype": "Purchase Receipt",
				"company": setup["company"],
				"supplier": setup["supplier"],
				"posting_date": "2026-11-20",
				"set_posting_time": 1,
				"items": [
					{"item_code": setup["feed_item"], "qty": 40, "rate": 22, "project": growing_code},
					{"item_code": setup["medicine_item"], "qty": 2, "rate": 15, "project": growing_code},
				],
			}
		)
		feed.insert(ignore_permissions=True)
		feed.submit()
		deaths = {
			1: [(2, "weak on arrival"), (1, None)],
			2: [(3, "pasty vent")],
			3: [(1, None)],
			4: [(2, None)],
		}
		for week in range(1, 5):
			card = frappe.get_doc(
				"Job Card",
				{"project": growing_code, "livestock_week": week, "docstatus": ["<", 2]},
			)
			if week == 4:
				# the open week gets a longer, half-done checklist to show the capture view
				for task, done in (("Weigh a sample of 10 birds", 1), ("Clean and refill drinkers", 0)):
					card.append("livestock_week_tasks", {"task": task, "done": done})
			for row in card.livestock_week_tasks:
				row.done = row.done if week == 4 else 1
			start = frappe.utils.add_days("2026-11-05", (week - 1) * 7 + 1)
			for qty, reason in deaths[week]:
				card.append("livestock_mortality", {"date": start, "qty": qty, "reason": reason})
			card.save(ignore_permissions=True)
			if week in (1, 2):
				frappe.get_doc(
					{
						"doctype": "File",
						"file_name": f"week-{week}.png",
						"attached_to_doctype": "Job Card",
						"attached_to_name": card.name,
						"content": _demo_png(90 + week * 6),
						"is_private": 0,
					}
				).insert(ignore_permissions=True)
			if week < 4:
				close_card(card.name)

	frappe.db.commit()  # nosemgrep: demo helper, run by hand via bench execute
	return {"selling": selling_code, "growing": growing_code}


DEMO_BATCHES = ("T-BRL-2026-10-01", "T-BRL-2026-11-05")


def clear_demo_batch() -> None:
	"""Cancel everything `demo_batch` booked, newest first, so the test site is clean again (commits)."""
	from frappe_livestock.livestock import housing

	def cancel(doctype, names):
		for name in names:
			doc = frappe.get_doc(doctype, name)
			doc.flags.ignore_permissions = True
			doc.flags.livestock_allow_cancel = True  # the demo's stage moves are undone on purpose
			doc.cancel()

	for project in DEMO_BATCHES:
		if not frappe.db.exists("Project", project):
			continue
		cards = frappe.get_all("Job Card", filters={"project": project}, pluck="name")
		for file in frappe.get_all(
			"File", filters={"attached_to_doctype": "Job Card", "attached_to_name": ["in", cards or [""]]}
		):
			frappe.delete_doc("File", file.name, ignore_permissions=True, force=True)
		for doctype in ("Sales Invoice", "POS Invoice"):
			cancel(
				doctype,
				frappe.get_all(
					f"{doctype} Item",
					filters={"project": project, "docstatus": 1},
					pluck="parent",
					distinct=True,
				),
			)
		cancel(
			"Stock Entry",
			frappe.get_all(
				"Stock Entry",
				filters={"project": project, "docstatus": 1},
				pluck="name",
				order_by="creation desc",
			),
		)
		cancel(
			"Job Card",
			frappe.get_all(
				"Job Card",
				filters={"project": project, "docstatus": 1},
				pluck="name",
				order_by="creation desc, sequence_id desc",
			),
		)
		for name in frappe.get_all("Job Card", filters={"project": project, "docstatus": 0}, pluck="name"):
			frappe.delete_doc("Job Card", name, ignore_permissions=True, force=True)
		receipts = frappe.get_all(
			"Purchase Receipt Item",
			filters={"project": project, "docstatus": 1},
			fields=["parent", "creation"],
			order_by="creation desc",
		)
		cancel("Purchase Receipt", list(dict.fromkeys(row.parent for row in receipts)))
		for slot in frappe.get_all("Warehouse", filters={"livestock_occupied_by": project}, pluck="name"):
			housing.release(slot, frappe.utils.today())
		# its documents stay as cancelled history; the Project goes so demo_batch can run again
		frappe.delete_doc("Project", project, ignore_permissions=True, force=True)
	previous = frappe.defaults.get_global_default(DEMO_COMPANY_KEY)
	if previous is not None:
		if previous:
			frappe.db.set_single_value("Livestock Settings", "company", previous)
		else:  # the site had none: leave it unset again rather than writing an empty required value
			frappe.db.delete("Singles", {"doctype": "Livestock Settings", "field": "company"})
			frappe.clear_document_cache("Livestock Settings", "Livestock Settings")
		frappe.defaults.clear_default(DEMO_COMPANY_KEY, parent="__default")
	frappe.db.commit()  # nosemgrep: demo helper, run by hand via bench execute
