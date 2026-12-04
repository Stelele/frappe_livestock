"""Batch metrics: a pure read over the ERPNext documents that already carry the batch's Project.

Stock purchases are invisible to ERPNext's own project costing (spec §12), so cost is summed here
from purchase rows tagged with the Project.
"""

import frappe
from frappe import _
from frappe.utils import cint, date_diff, flt, getdate, today

from frappe_livestock.livestock.purchases import current_location


def _final_item(tpl) -> str | None:
	return tpl.stages[-1].stage_item if tpl.stages else None


def _card_deaths(project: str) -> int:
	row = frappe.db.sql(
		"""
		select coalesce(sum(m.qty), 0) from `tabLivestock Mortality Log` m
		join `tabJob Card` jc on jc.name = m.parent and m.parenttype = 'Job Card'
		where jc.project = %s and jc.docstatus < 2
		""",
		project,
	)
	return cint(row[0][0])


def _selling_deaths(project: str, final_item: str) -> int:
	"""Material Issues of the final stage item against the project (the sell-out write-off issues the
	batch's input items, never the final item, so they are not counted)."""
	row = frappe.db.sql(
		"""
		select coalesce(sum(d.qty), 0) from `tabStock Entry Detail` d
		join `tabStock Entry` se on se.name = d.parent
		where se.docstatus = 1 and se.purpose = 'Material Issue' and se.project = %s and d.item_code = %s
		""",
		(project, final_item),
	)
	return cint(row[0][0])


def _sales(project: str, final_item: str) -> tuple[float, float]:
	"""(birds sold, revenue). Sales Invoice rows plus POS Invoice rows not yet consolidated into one."""
	sold = revenue = 0.0
	for doctype, extra in (
		("Sales Invoice", ""),
		("POS Invoice", "and p.status != 'Consolidated'"),
	):
		rows = frappe.db.sql(
			f"""
			select d.item_code, d.stock_qty, d.base_net_amount, p.update_stock
			from `tab{doctype} Item` d join `tab{doctype}` p on p.name = d.parent
			where p.docstatus = 1 and d.project = %s {extra}
			""",
			project,
			as_dict=True,
		)
		for row in rows:
			revenue += flt(row.base_net_amount)
			if row.item_code == final_item and cint(row.update_stock):
				sold += flt(row.stock_qty)
	return sold, revenue


def _cost(project: str) -> float:
	"""Submitted Purchase Invoice rows plus the not-yet-invoiced part of Purchase Receipt rows.

	A receipt row is invoiced by Purchase Invoice rows raised from it (pr_detail), or from the order
	line it came from (po_detail, shared across that line's receipt rows by received qty); the billed
	qty is deducted pro rata, so a receipt later invoiced is counted once.
	"""
	invoiced = frappe.db.sql(
		"""
		select coalesce(sum(d.base_net_amount), 0) from `tabPurchase Invoice Item` d
		join `tabPurchase Invoice` p on p.name = d.parent
		where p.docstatus = 1 and d.project = %s
		""",
		project,
	)[0][0]
	uninvoiced = frappe.db.sql(
		"""
		select coalesce(sum(
			r.base_net_amount * case when r.qty = 0 then 1
				else greatest(
					1 - coalesce(b.billed_qty, 0) / r.qty - coalesce(o.billed_qty / nullif(o.received_qty, 0), 0),
					0
				) end
		), 0)
		from `tabPurchase Receipt Item` r
		join `tabPurchase Receipt` p on p.name = r.parent
		left join (
			-- invoice rows raised from the receipt bill that receipt row
			select pi.pr_detail as receipt_row, sum(pi.qty) as billed_qty
			from `tabPurchase Invoice Item` pi
			join `tabPurchase Invoice` pinv on pinv.name = pi.parent
			where pinv.docstatus = 1 and nullif(pi.pr_detail, '') is not null
			group by pi.pr_detail
		) b on b.receipt_row = r.name
		left join (
			-- invoice rows raised from the order bill the order line, shared by its receipt rows
			-- in proportion to what each received
			select billed.po_detail, billed.billed_qty, received.received_qty
			from (
				select pi.po_detail, sum(pi.qty) as billed_qty
				from `tabPurchase Invoice Item` pi
				join `tabPurchase Invoice` pinv on pinv.name = pi.parent
				where pinv.docstatus = 1 and nullif(pi.pr_detail, '') is null
					and nullif(pi.po_detail, '') is not null
				group by pi.po_detail
			) billed
			join (
				select purchase_order_item, sum(qty) as received_qty
				from `tabPurchase Receipt Item`
				where docstatus = 1 and nullif(purchase_order_item, '') is not null
				group by purchase_order_item
			) received on received.purchase_order_item = billed.po_detail
		) o on o.po_detail = r.purchase_order_item
		where p.docstatus = 1 and r.project = %s
		""",
		project,
	)[0][0]
	return flt(invoiced) + flt(uninvoiced)


def batch_metrics(project: str, as_of: str | None = None) -> dict:
	"""Headline numbers of one batch. `as_of` (default today) only sets age and week."""
	batch = frappe.db.get_value(
		"Project",
		project,
		[
			"name",
			"livestock_template",
			"livestock_status",
			"livestock_placement_date",
			"livestock_placed_qty",
			"livestock_stage_idx",
		],
		as_dict=True,
	)
	if not batch:
		frappe.throw(_("Batch {0} not found").format(project))
	tpl = frappe.get_cached_doc("Livestock Template", batch.livestock_template)
	final_item = _final_item(tpl)
	placed = cint(batch.livestock_placed_qty)

	age_days = max(date_diff(as_of or today(), getdate(batch.livestock_placement_date)), 0)
	idx = cint(batch.livestock_stage_idx)
	if batch.livestock_status == "Growing" and idx < len(tpl.stages):
		stage_label = tpl.stages[idx].stage_item
	else:
		stage_label = "Selling" if batch.livestock_status == "Selling" else batch.livestock_status

	deaths = _card_deaths(project) + (_selling_deaths(project, final_item) if final_item else 0)
	sold, revenue = _sales(project, final_item) if final_item else (0.0, 0.0)
	alive = max(placed - deaths - sold, 0)
	cost = _cost(project)
	return {
		"code": batch.name,
		"template": batch.livestock_template,
		"status": batch.livestock_status,
		"placement_date": batch.livestock_placement_date,
		"age_days": age_days,
		"week": age_days // 7 + 1,
		"stage_label": stage_label,
		"location": current_location(project),
		"placed": placed,
		"deaths": deaths,
		"alive": alive,
		"sold": sold,
		"cost_to_date": cost,
		# Per bird that made it (alive or sold): stays steady while selling instead of rising as stock falls.
		"cost_per_bird": round(cost / (alive + sold), 2) if alive + sold > 0 else 0,
		"est_mortality_loss": round(deaths * cost / placed, 2) if placed else 0,
		"revenue": revenue,
		"profit": revenue - cost,
	}
