"""Batch metrics: a pure read over the ERPNext documents that already carry the batch's Project.

Stock purchases are invisible to ERPNext's own project costing (spec §12), so cost is summed here
from purchase rows tagged with the Project. Every figure can be taken as of a past date (spec §7).
"""

from bisect import bisect_right

import frappe
from frappe import _
from frappe.utils import cint, date_diff, flt, getdate, today

from frappe_livestock.livestock import history
from frappe_livestock.livestock.purchases import current_location


def _final_item(tpl) -> str | None:
	return tpl.stages[-1].stage_item if tpl.stages else None


def _date_cut(column: str, as_of: str | None) -> str:
	"""An `and <column> <= %(as_of)s` clause, or nothing when there is no cut-off."""
	return f"and {column} <= %(as_of)s" if as_of else ""


def _card_deaths(project: str, as_of: str | None = None) -> int:
	row = frappe.db.sql(
		f"""
		select coalesce(sum(m.qty), 0) from `tabLivestock Mortality Log` m
		join `tabJob Card` jc on jc.name = m.parent and m.parenttype = 'Job Card'
		where jc.project = %(project)s and jc.docstatus < 2 {_date_cut("m.date", as_of)}
		""",
		{"project": project, "as_of": as_of},
	)
	return cint(row[0][0])


def _selling_deaths(project: str, final_item: str, as_of: str | None = None) -> int:
	"""Material Issues of the final stage item against the project (the sell-out write-off issues the
	batch's input items, never the final item, so they are not counted)."""
	row = frappe.db.sql(
		f"""
		select coalesce(sum(d.qty), 0) from `tabStock Entry Detail` d
		join `tabStock Entry` se on se.name = d.parent
		where se.docstatus = 1 and se.purpose = 'Material Issue' and se.project = %(project)s
			and d.item_code = %(item)s {_date_cut("se.posting_date", as_of)}
		""",
		{"project": project, "item": final_item, "as_of": as_of},
	)
	return cint(row[0][0])


def _sales(project: str, final_item: str, as_of: str | None = None) -> tuple[float, float]:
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
			where p.docstatus = 1 and d.project = %(project)s {extra} {_date_cut("p.posting_date", as_of)}
			""",
			{"project": project, "as_of": as_of},
			as_dict=True,
		)
		for row in rows:
			revenue += flt(row.base_net_amount)
			if row.item_code == final_item and cint(row.update_stock):
				sold += flt(row.stock_qty)
	return sold, revenue


def _in(values) -> tuple:
	"""A non-empty tuple for an SQL `in`, so a query keeps running (and costing one query) with no values."""
	return tuple(values) or ("",)


def _cumulative(entries: list[tuple[str, float]]) -> tuple[list[str], list[float]]:
	"""Dates in order and the running total at each, so "the total up to a day" is one bisect."""
	dates, totals, running = [], [], 0.0
	for on, amount in sorted(entries):
		running += amount
		dates.append(on)
		totals.append(running)
	return dates, totals


def _up_to(cumulative: tuple[list[str], list[float]], day: str) -> float:
	dates, totals = cumulative
	at = bisect_right(dates, day)
	return totals[at - 1] if at else 0.0


class _CostModel:
	"""The §7 cost rule over every batch's purchase rows, loaded in five queries however many batches.

	Submitted Purchase Invoice rows posted on or before a day, plus the part of Purchase Receipt rows
	posted on or before it that no invoice posted by then has billed. So a receipt counts on its
	receipt date, and an invoice billing a different amount moves the cost by the difference on its
	own date.

	A receipt row is invoiced by Purchase Invoice rows raised from it (pr_detail), or from the order
	line it came from (po_detail, shared across that line's receipt rows by received qty); the billed
	qty is deducted pro rata, so a receipt later invoiced is counted once.

	`groups` ({batch: item groups}) limits each batch to the rows of those item groups; None counts
	every row. Rows are loaded up to `to_date` (None: no cut-off).
	"""

	def __init__(self, projects: list[str], groups: dict[str, set] | None, to_date: str | None):
		cut = "and {} <= %(to)s" if to_date else ""
		values = {"projects": _in(projects), "to": to_date}

		def counted(project, group):
			return groups is None or group in groups[project]

		self.invoices: dict[str, list] = {}
		for project, on, amount, group in frappe.db.sql(
			f"""
			select d.project, pinv.posting_date, d.base_net_amount, i.item_group
			from `tabPurchase Invoice Item` d
			join `tabPurchase Invoice` pinv on pinv.name = d.parent
			left join `tabItem` i on i.name = d.item_code
			where pinv.docstatus = 1 and d.project in %(projects)s {cut.format("pinv.posting_date")}
			""",
			values,
		):
			if counted(project, group):
				self.invoices.setdefault(project, []).append((str(on), flt(amount)))
		self.invoice_totals = {p: _cumulative(rows) for p, rows in self.invoices.items()}

		receipts = frappe.db.sql(
			f"""
			select r.name, r.project, p.posting_date, r.base_net_amount, r.qty, r.purchase_order_item,
				i.item_group
			from `tabPurchase Receipt Item` r
			join `tabPurchase Receipt` p on p.name = r.parent
			left join `tabItem` i on i.name = r.item_code
			where p.docstatus = 1 and r.project in %(projects)s {cut.format("p.posting_date")}
			""",
			values,
		)
		self.receipts: dict[str, list] = {}
		for name, project, on, amount, qty, line, group in receipts:
			if counted(project, group):
				self.receipts.setdefault(project, []).append((name, str(on), flt(amount), flt(qty), line))

		billed_by_receipt: dict[str, list] = {}
		for row, on, qty in frappe.db.sql(
			f"""
			select pi.pr_detail, pinv.posting_date, pi.qty from `tabPurchase Invoice Item` pi
			join `tabPurchase Invoice` pinv on pinv.name = pi.parent
			where pinv.docstatus = 1 and pi.pr_detail in %(rows)s {cut.format("pinv.posting_date")}
			""",
			{**values, "rows": _in(r[0] for r in receipts)},
		):
			billed_by_receipt.setdefault(row, []).append((str(on), flt(qty)))
		lines = {r[5] for r in receipts if r[5]}
		billed_by_line: dict[str, list] = {}
		for line, on, qty in frappe.db.sql(
			f"""
			select pi.po_detail, pinv.posting_date, pi.qty from `tabPurchase Invoice Item` pi
			join `tabPurchase Invoice` pinv on pinv.name = pi.parent
			where pinv.docstatus = 1 and nullif(pi.pr_detail, '') is null and pi.po_detail in %(lines)s
				{cut.format("pinv.posting_date")}
			""",
			{**values, "lines": _in(lines)},
		):
			billed_by_line.setdefault(line, []).append((str(on), flt(qty)))
		received_by_line: dict[str, list] = {}
		for line, on, qty in frappe.db.sql(
			f"""
			select ri.purchase_order_item, pr.posting_date, ri.qty from `tabPurchase Receipt Item` ri
			join `tabPurchase Receipt` pr on pr.name = ri.parent
			where pr.docstatus = 1 and ri.purchase_order_item in %(lines)s {cut.format("pr.posting_date")}
			""",
			{**values, "lines": _in(lines)},
		):
			received_by_line.setdefault(line, []).append((str(on), flt(qty)))
		self.billed_by_receipt = {k: _cumulative(v) for k, v in billed_by_receipt.items()}
		self.billed_by_line = {k: _cumulative(v) for k, v in billed_by_line.items()}
		self.received_by_line = {k: _cumulative(v) for k, v in received_by_line.items()}

		# the days a batch's cost can move: its own documents, and the billing or receipts of its rows and lines
		self.days: dict[str, set] = {}
		for project, rows in self.invoices.items():
			self.days.setdefault(project, set()).update(on for on, _a in rows)
		for project, rows in self.receipts.items():
			days = self.days.setdefault(project, set())
			for name, on, _amount, _qty, line in rows:
				days.add(on)
				days.update(d for d, _q in billed_by_receipt.get(name, []))
				if line:
					for source in (billed_by_line, received_by_line):
						days.update(d for d, _q in source.get(line, []))

	def at(self, project: str, day: str) -> float:
		"""The batch's cost as of `day`."""
		totals = self.invoice_totals.get(project)
		total = _up_to(totals, day) if totals else 0.0
		for name, on, amount, qty, line in self.receipts.get(project, []):
			if on > day:
				continue
			if not qty:
				total += amount
				continue
			received = _up_to(self.received_by_line.get(line, ([], [])), day)
			by_order = _up_to(self.billed_by_line.get(line, ([], [])), day) / received if received else 0
			billed = _up_to(self.billed_by_receipt.get(name, ([], [])), day) / qty
			total += amount * max(1 - billed - by_order, 0)
		return total


def cost_as_of(projects: list[str], as_of: str | None) -> dict[str, float]:
	"""Each batch's cost as of `as_of` (no cut-off when None), in company currency (spec §7)."""
	if not projects:
		return {}
	as_of = str(getdate(as_of)) if as_of else None
	model = _CostModel(projects, None, as_of)
	return {project: model.at(project, as_of or "9999-12-31") for project in projects}


def _cost_by_date(projects: list[str], groups: dict[str, set], from_date: str, to_date: str) -> dict:
	"""{project: {date: cost added that day}} for days in from_date..to_date: `cost_as_of` at each day
	minus the day before, counting only rows of the item groups in `groups[project]`. Cost only moves
	on a document's date, so each batch is evaluated on its own such dates and nowhere else."""
	model = _CostModel(projects, groups, to_date)
	added = {}
	for project in projects:
		days = sorted(model.days.get(project, ()))
		last = 0.0
		for day in days:
			now = model.at(project, day)
			if day >= from_date and now != last:
				added.setdefault(project, {})[day] = now - last
			last = now
	return added


def _template_facts(projects: list[str]) -> dict[str, tuple]:
	"""{project: (final stage item, input item groups)} from each batch's template; a name that is
	not a batch (no template) is left out."""
	templates = dict(
		frappe.db.get_all(
			"Project",
			filters={"name": ("in", projects)},
			fields=["name", "livestock_template"],
			as_list=True,
		)
	)
	facts = {}
	for project, template in templates.items():
		if not template:
			continue
		tpl = frappe.get_cached_doc("Livestock Template", template)
		facts[project] = (_final_item(tpl), {row.item_group for row in tpl.input_item_groups})
	return facts


def _raw_flows(projects: list[str], from_date: str, to_date: str) -> dict[str, dict[str, dict]]:
	"""Per batch, per day with a document, the four flows unrounded. Names that are not batches are
	left out. A fixed number of queries, whatever the batches or days."""
	from_date, to_date = str(getdate(from_date)), str(getdate(to_date))
	facts = _template_facts(projects) if projects else {}
	projects = [project for project in projects if project in facts]
	days: dict[str, dict[str, dict]] = {project: {} for project in projects}
	if not projects:
		return days
	bounds = {"projects": _in(projects), "from": from_date, "to": to_date}

	def day(project, on) -> dict:
		return days[project].setdefault(
			str(on), {"deaths": 0, "sold": 0, "revenue": 0.0, "inputs_bought": 0.0}
		)

	for project, on, qty in frappe.db.sql(
		"""
		select jc.project, m.date, sum(m.qty) from `tabLivestock Mortality Log` m
		join `tabJob Card` jc on jc.name = m.parent and m.parenttype = 'Job Card'
		where jc.project in %(projects)s and jc.docstatus < 2 and m.date between %(from)s and %(to)s
		group by jc.project, m.date
		""",
		bounds,
	):
		day(project, on)["deaths"] += cint(qty)
	for project, on, item, qty in frappe.db.sql(
		"""
		select se.project, se.posting_date, d.item_code, sum(d.qty) from `tabStock Entry Detail` d
		join `tabStock Entry` se on se.name = d.parent
		where se.docstatus = 1 and se.purpose = 'Material Issue' and se.project in %(projects)s
			and se.posting_date between %(from)s and %(to)s
		group by se.project, se.posting_date, d.item_code
		""",
		bounds,
	):
		if item == facts[project][0]:
			day(project, on)["deaths"] += cint(qty)
	for doctype, extra in (("Sales Invoice", ""), ("POS Invoice", "and p.status != 'Consolidated'")):
		for project, on, item, update_stock, qty, amount in frappe.db.sql(
			f"""
			select d.project, p.posting_date, d.item_code, p.update_stock, sum(d.stock_qty), sum(d.base_net_amount)
			from `tab{doctype} Item` d join `tab{doctype}` p on p.name = d.parent
			where p.docstatus = 1 and d.project in %(projects)s {extra}
				and p.posting_date between %(from)s and %(to)s
			group by d.project, p.posting_date, d.item_code, p.update_stock
			""",
			bounds,
		):
			entry = day(project, on)
			entry["revenue"] += flt(amount)
			if item == facts[project][0] and cint(update_stock):
				entry["sold"] += cint(qty)
	groups = {project: facts[project][1] for project in projects}
	for project, added in _cost_by_date(projects, groups, from_date, to_date).items():
		for on, amount in added.items():
			day(project, on)["inputs_bought"] += amount

	return days


def daily_flows(projects: list[str], from_date: str, to_date: str) -> dict[str, dict[str, dict]]:
	"""Per batch, per day from_date..to_date inclusive (days with activity only): deaths, birds sold,
	revenue and inputs bought. One grouped query per source, however many batches or days.

	Card deaths are dated by their mortality row, selling deaths, sales and invoices by posting date.
	Inputs are the template's input item groups by the §7 cost rule: cost as of the day minus the day
	before, so a receipt counts on its date and an invoice moves it by the difference on its own.
	"""
	flows = {}
	for project, days in _raw_flows(projects, from_date, to_date).items():
		flows[project] = {
			on: {
				**entry,
				"revenue": round(entry["revenue"], 2),
				"inputs_bought": round(entry["inputs_bought"], 2),
			}
			for on, entry in days.items()
			if round(entry["revenue"], 2)
			or round(entry["inputs_bought"], 2)
			or entry["deaths"]
			or entry["sold"]
		}
	return flows


def period_flows(projects: list[str], from_date: str, to_date: str) -> dict[str, dict]:
	"""Per batch totals of `daily_flows` over from_date..to_date inclusive, zeros where nothing happened."""
	flows = {}
	for project, days in _raw_flows(projects, from_date, to_date).items():
		flows[project] = {
			"deaths": sum(d["deaths"] for d in days.values()),
			"sold": sum(d["sold"] for d in days.values()),
			"revenue": round(sum(d["revenue"] for d in days.values()), 2),
			"inputs_bought": round(sum(d["inputs_bought"] for d in days.values()), 2),
		}
	return flows


def batch_metrics(project: str, as_of: str | None = None) -> dict:
	"""Headline numbers of one batch as of `as_of`: documents dated after it are left out, and its
	status, stage and location are rebuilt from the stay history.

	`as_of` of today or later (or none) is the batch as it stands now, exactly as the desk shows it:
	every document counts and status, stage and location are the Project's own. `as_of` only sets
	age and week then.
	"""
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
			"livestock_ended_on",
		],
		as_dict=True,
	)
	if not batch:
		frappe.throw(_("Batch {0} not found").format(project))
	tpl = frappe.get_cached_doc("Livestock Template", batch.livestock_template)
	final_item = _final_item(tpl)
	placed = cint(batch.livestock_placed_qty)
	ended_on = batch.livestock_ended_on

	age_days = max(date_diff(as_of or today(), getdate(batch.livestock_placement_date)), 0)
	# only a past date is rebuilt: today's view is the live one (no cut-off, the Project's own fields)
	cut = as_of if as_of and getdate(as_of) < getdate(today()) else None
	if cut:
		state = history.snapshot(project, cut)
		status, stage, location = state["status"], state["stage"], state["location"]
		if status == "Completed":
			# sold out: the batch is nowhere, as the desk shows it
			location = None
		if ended_on and getdate(ended_on) > getdate(cut):
			ended_on = None
	else:
		status, location = batch.livestock_status, current_location(project)
		idx = cint(batch.livestock_stage_idx)
		if status == "Growing" and idx < len(tpl.stages):
			stage = tpl.stages[idx].stage_item
		else:
			stage = "Selling" if status in ("Selling", "Completed") else None
	stage_label = stage if stage and status in ("Growing", "Selling") else status

	deaths = _card_deaths(project, cut) + (_selling_deaths(project, final_item, cut) if final_item else 0)
	sold, revenue = _sales(project, final_item, cut) if final_item else (0.0, 0.0)
	alive = max(placed - deaths - sold, 0)
	cost = cost_as_of([project], cut)[project]
	return {
		"code": batch.name,
		"template": batch.livestock_template,
		"status": status,
		"stage": stage,
		"placement_date": batch.livestock_placement_date,
		"ended_on": ended_on,
		"age_days": age_days,
		"week": age_days // 7 + 1,
		"stage_label": stage_label,
		"location": location,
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
