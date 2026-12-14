import json
from unittest import mock

import frappe
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.tests.permission_test_utils import as_user, make_company_fenced_user, make_fenced_user
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time
from frappe.utils import date_diff, getdate

from frappe_livestock.api import dashboard
from frappe_livestock.livestock import history, housing, selling, stage_change
from frappe_livestock.livestock.metrics import batch_metrics, period_flows
from frappe_livestock.tests.factories import (
	_demo_png,
	bare_batch,
	make_broiler_setup,
	other_company,
	receive_chicks,
	run_to_selling,
)

CODE = "T-BRL-2026-12-01"


class TestDashboardApi(ERPNextTestSuite):
	def setUp(self):
		# Frappe caches each doctype's new-doc defaults per process, today's date included
		frappe.local.new_doc_templates.clear()
		self.setup = make_broiler_setup()
		self.company = self.setup["company"]
		for slot in self.setup["brooder_slots"] + self.setup["grow_slots"]:
			frappe.db.set_value(
				"Warehouse", slot, {"livestock_occupied_by": None, "livestock_last_emptied_on": "2026-11-01"}
			)
		frappe.db.set_value(
			"Project", {"livestock_status": ["in", ["Growing", "Selling"]]}, "livestock_status", "Completed"
		)
		housing.ensure_all_slot_workstations(self.company)

	def _seed(self):
		"""500 chicks placed 2026-12-01, 3 card deaths on 12-03, moved 12-29 and 01-19, then on
		2027-01-22 two selling deaths and 100 sold. Week 1's card has one photo and one document."""
		receive_chicks(500, "2026-12-01", rate=1.0)
		card = frappe.get_doc("Job Card", {"project": CODE, "livestock_week": 1})
		card.append("livestock_mortality", {"date": "2026-12-03", "qty": 3, "reason": "test"})
		card.save(ignore_permissions=True)
		for file_name, content in (("week-1.png", _demo_png(8)), ("notes.txt", b"notes")):
			frappe.get_doc(
				{
					"doctype": "File",
					"file_name": file_name,
					"attached_to_doctype": "Job Card",
					"attached_to_name": card.name,
					"content": content,
					"is_private": 0,
				}
			).insert(ignore_permissions=True)
		for on in ("2026-12-29", "2027-01-19"):
			with freeze_time(f"{on} 12:00:00"):
				stage_change.confirm(CODE, on)
		with freeze_time("2027-01-22 12:00:00"):
			selling.log_selling_mortality(CODE, 2, "2027-01-22", "heat")
			si = create_sales_invoice(
				company=self.company,
				item_code="T-Broiler",
				qty=100,
				rate=5,
				warehouse=self.setup["selling_warehouse"],
				update_stock=1,
				posting_date="2027-01-22",
				use_serial_batch_fields=1,
				do_not_save=True,
			)
			si.items[0].batch_no = f"{CODE}-S2"
			si.insert(ignore_permissions=True)
			si.submit()
		return card.name

	def _codes(self, result):
		return [b["batch"] for b in result["batches"]]

	def test_batches_in_period_includes_running_and_ended_inside(self):
		ended_before = bare_batch("T-DASH-A", "2026-09-01", "Completed", ended_on="2026-10-20")
		ended_inside = bare_batch("T-DASH-B", "2026-10-01", "Completed", ended_on="2026-11-15")
		running = bare_batch("T-DASH-C", "2026-11-10")
		placed_after = bare_batch("T-DASH-D", "2026-12-02")
		cancelled = bare_batch("T-DASH-E", "2026-11-05", "Cancelled")

		with freeze_time("2026-12-04 12:00:00"):
			result = dashboard.batches_in_period(self.company, "2026-11-01", "2026-11-30")

		codes = self._codes(result)
		ours = [c for c in codes if c in (ended_before, ended_inside, running, placed_after, cancelled)]
		# oldest placement first
		self.assertEqual(ours, [ended_inside, running])
		entry = result["batches"][codes.index(ended_inside)]
		self.assertEqual(
			(entry["template"], entry["placement_date"], entry["ended_on"]),
			("T-Broiler", "2026-10-01", "2026-11-15"),
		)
		self.assertEqual(set(entry["in_period"]), {"deaths", "sold", "revenue", "inputs_bought"})
		json.dumps(result)  # JSON-safe

	def test_batches_in_period_past_month_snapshot(self):
		self._seed()
		with freeze_time("2027-01-25 12:00:00"):
			result = dashboard.batches_in_period(self.company, "2026-12-01", "2026-12-31")
			expected = batch_metrics(CODE, "2026-12-31")

		self.assertEqual(
			result["period"],
			{"from_date": "2026-12-01", "to_date": "2026-12-31", "as_of": "2026-12-31", "is_past": True},
		)
		entry = result["batches"][self._codes(result).index(CODE)]
		as_of = entry["as_of"]
		self.assertEqual(as_of["alive"], expected["alive"])
		self.assertEqual(as_of["alive"], 497)
		self.assertIsNone(as_of["move_due"])
		self.assertEqual((as_of["status"], as_of["stage"]), ("Growing", "T-Broiler"))
		self.assertIn(as_of["location"], self.setup["grow_slots"])
		self.assertEqual((as_of["sold"], as_of["revenue"], as_of["cost_to_date"]), (0, 0, 500))
		self.assertEqual(as_of["cost_per_bird"], round(500 / 497, 2))
		self.assertEqual(as_of["profit"], -500)
		self.assertEqual((as_of["age_days"], as_of["week"]), (30, 5))
		self.assertEqual(entry["in_period"], {"deaths": 3, "sold": 0, "revenue": 0, "inputs_bought": 0})
		json.dumps(result)

	def test_this_week_as_of_is_today(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-03 12:00:00"):
			result = dashboard.batches_in_period(self.company, "2026-11-29", "2026-12-05")
		self.assertEqual(
			result["period"],
			{"from_date": "2026-11-29", "to_date": "2026-12-05", "as_of": "2026-12-03", "is_past": False},
		)
		entry = result["batches"][self._codes(result).index(CODE)]
		self.assertIs(entry["as_of"]["move_due"], False)
		self.assertEqual(entry["as_of"]["alive"], 500)

		# the brooder stage ends on 2026-12-28; three days on (the reminder's default) it is overdue
		with freeze_time("2026-12-30 12:00:00"):
			due = dashboard.batches_in_period(self.company, "2026-12-27", "2027-01-02")
		with freeze_time("2026-12-31 12:00:00"):
			overdue = dashboard.batches_in_period(self.company, "2026-12-27", "2027-01-02")
		move = due["batches"][self._codes(due).index(CODE)]["as_of"]["move_due"]
		self.assertEqual(move, {"to": "T-Grow House", "due_on": "2026-12-28", "overdue": False})
		move = overdue["batches"][self._codes(overdue).index(CODE)]["as_of"]["move_due"]
		self.assertEqual(move, {"to": "T-Grow House", "due_on": "2026-12-28", "overdue": True})

	def test_other_company_batches_never_appear(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		company = other_company()
		theirs = bare_batch("T-DASH-OTHER", "2026-11-20", company=company)

		with freeze_time("2026-12-03 12:00:00"):
			mine = dashboard.batches_in_period(self.company, "2026-11-01", "2026-12-31")
			detail = dashboard.batch_detail(CODE, "2026-11-01", "2026-12-31")
			other = dashboard.batches_in_period(company, "2026-11-01", "2026-12-31")
			overview = dashboard.farm_overview(self.company, "2026-11-01", "2026-12-31")

		self.assertIn(CODE, self._codes(mine))
		self.assertNotIn(theirs, self._codes(mine))
		self.assertNotIn(theirs, json.dumps(mine))
		self.assertNotIn(theirs, json.dumps(detail))
		self.assertNotIn(theirs, json.dumps(overview))
		self.assertEqual(overview["cards"]["placed"]["value"], 500)
		# the other company does list it (the check above is not vacuous), and none of ours
		self.assertIn(theirs, self._codes(other))
		self.assertNotIn(CODE, self._codes(other))

		# a user fenced to our company can't reach the other company's batch either way
		user = make_company_fenced_user("lv-dash-fenced@example.com", ["Projects User"], self.company)
		with as_user(user), freeze_time("2026-12-03 12:00:00"):
			self.assertIn(
				CODE, self._codes(dashboard.batches_in_period(self.company, "2026-11-01", "2026-12-31"))
			)
			self.assertRaises(
				frappe.PermissionError, dashboard.batches_in_period, company, "2026-11-01", "2026-12-31"
			)
			self.assertRaises(
				frappe.PermissionError, dashboard.batch_detail, theirs, "2026-11-01", "2026-12-31"
			)

	def test_batch_detail_weeks_stays_daily(self):
		card = self._seed()
		with freeze_time("2027-01-25 12:00:00"):
			result = dashboard.batch_detail(CODE, "2027-01-15", "2027-01-31")

		self.assertEqual(
			result["period"],
			{"from_date": "2027-01-15", "to_date": "2027-01-31", "as_of": "2027-01-25", "is_past": False},
		)
		self.assertEqual(result["batch"]["batch"], CODE)
		self.assertEqual(result["batch"]["as_of"]["alive"], 395)
		self.assertEqual(result["batch"]["in_period"]["sold"], 100)

		weeks = result["weeks"]
		self.assertEqual([w["week"] for w in weeks], [1, 2, 3, 4, 5, 6, 7])
		first = weeks[0]
		self.assertEqual(
			{k: first[k] for k in ("start", "end", "status", "deaths", "photos", "job_card")},
			{
				"start": "2026-12-01",
				"end": "2026-12-07",
				"status": "Closed",
				"deaths": 3,
				"photos": 1,
				"job_card": card,
			},
		)
		self.assertEqual((first["tasks_total"], first["stage"]), (1, "T-Day-Old Chick"))
		self.assertIn(first["location"], self.setup["brooder_slots"])
		self.assertEqual(weeks[4]["stage"], "T-Broiler Grower")
		self.assertIn(weeks[4]["location"], self.setup["grow_slots"])
		self.assertEqual(
			set(first),
			{
				"week",
				"start",
				"end",
				"status",
				"stage",
				"location",
				"deaths",
				"tasks_done",
				"tasks_total",
				"photos",
				"job_card",
			},
		)

		self.assertEqual(
			result["stays"],
			[
				{
					"location": s["location"],
					"stage": s["stage"],
					"from": str(s["from"]),
					"to": s["to"] and str(s["to"]),
				}
				for s in history.stays(CODE)
			],
		)
		self.assertEqual(result["stays"][-1]["to"], None)

		daily = result["daily"]
		# the range's overlap with the batch's life ends at today
		self.assertEqual((daily[0]["date"], daily[-1]["date"]), ("2027-01-15", "2027-01-25"))
		self.assertEqual(len(daily), 11)
		by_day = {d["date"]: d for d in daily}
		self.assertEqual(by_day["2027-01-21"]["alive"], 497)
		self.assertEqual(
			by_day["2027-01-22"],
			{
				"date": "2027-01-22",
				"deaths": 2,
				"sold": 100,
				"revenue": 500,
				"inputs_bought": 0,
				"alive": 395,
			},
		)
		self.assertEqual(
			by_day["2027-01-23"],
			{"date": "2027-01-23", "deaths": 0, "sold": 0, "revenue": 0, "inputs_bought": 0, "alive": 395},
		)
		json.dumps(result)

		# a range from before placement starts the daily series on the placement date
		with freeze_time("2027-01-25 12:00:00"):
			early = dashboard.batch_detail(CODE, "2026-11-25", "2026-12-04")
		self.assertTrue(early["period"]["is_past"])
		self.assertEqual(early["daily"][0]["date"], "2026-12-01")
		self.assertEqual(len(early["daily"]), 4)
		self.assertEqual([d["alive"] for d in early["daily"]], [500, 500, 497, 497])
		self.assertIsNone(early["weeks"][0]["tasks_done"])
		self.assertIsNone(early["batch"]["as_of"]["move_due"])

	def _page_queries(self):
		"""SQL queries `batches_in_period` issues on top of each batch's own `batch_metrics`."""
		with freeze_time("2026-12-31 12:00:00"):
			with mock.patch.object(frappe.db, "sql", wraps=frappe.db.sql) as spy:
				in_metrics = []

				def metrics(*args, **kwargs):
					before = spy.call_count
					try:
						return batch_metrics(*args, **kwargs)
					finally:
						in_metrics.append(spy.call_count - before)

				with mock.patch.object(dashboard, "batch_metrics", metrics):
					result = dashboard.batches_in_period(self.company, "2026-12-27", "2027-01-02")
			return spy.call_count - sum(in_metrics), result

	def test_move_due_query_count_does_not_grow_with_batches(self):
		days = ("2026-12-01", "2026-12-02", "2026-12-03")
		for day in days:
			receive_chicks(100, day, rate=1.0)
			# free the slot so the next batch can be placed
			for slot in self.setup["brooder_slots"]:
				frappe.db.set_value("Warehouse", slot, "livestock_occupied_by", None)
			if day == days[0]:
				self._page_queries()  # warm the caches
				one, result = self._page_queries()
		three, result = self._page_queries()

		moves = {b["batch"]: b["as_of"]["move_due"] for b in result["batches"]}
		self.assertEqual(
			[moves[f"T-BRL-{day}"]["due_on"] for day in days], ["2026-12-28", "2026-12-29", "2026-12-30"]
		)
		self.assertEqual(one, three)

	def test_read_needs_project_read(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		reader = make_fenced_user("lv-dash-accounts@example.com", ["Accounts User"])
		outsider = make_fenced_user("lv-dash-outsider@example.com", ["HR User"])
		with freeze_time("2026-12-03 12:00:00"):
			with as_user(reader):
				result = dashboard.batches_in_period(self.company, "2026-11-01", "2026-12-31")
				self.assertEqual(result["batches"], [])
				self.assertRaises(
					frappe.PermissionError, dashboard.batch_detail, CODE, "2026-11-01", "2026-12-31"
				)
			with as_user(outsider):
				self.assertRaises(
					frappe.PermissionError,
					dashboard.batches_in_period,
					self.company,
					"2026-11-01",
					"2026-12-31",
				)

	def test_bad_dates_refused(self):
		for from_date, to_date in (
			("2026-12-05", "2026-12-01"),
			("2026-13-01", "2026-12-31"),
			("2026-12-01", "2026-12-32"),
			("01-12-2026", "2026-12-31"),
			("2026-12-01", None),
		):
			self.assertRaises(frappe.ValidationError, dashboard._period, from_date, to_date)
		self.assertRaises(
			frappe.ValidationError, dashboard.batches_in_period, self.company, "2026-12-05", "2026-12-01"
		)
		self.assertRaises(frappe.ValidationError, dashboard.batch_detail, CODE, "2026-13-01", "2026-12-31")

	# farm_overview (spec §6.1)

	def _sell_rest(self, qty, on):
		with freeze_time(f"{on} 12:00:00"):
			si = create_sales_invoice(
				company=self.company,
				item_code="T-Broiler",
				qty=qty,
				rate=5,
				warehouse=self.setup["selling_warehouse"],
				update_stock=1,
				posting_date=on,
				use_serial_batch_fields=1,
				do_not_save=True,
			)
			si.items[0].batch_no = f"{CODE}-S2"
			si.insert(ignore_permissions=True)
			si.submit()

	def _values(self, cards, key):
		return {name: card[key] for name, card in cards.items()}

	def test_overview_cards_and_prev(self):
		self._seed()
		with freeze_time("2027-01-25 12:00:00"):
			result = dashboard.farm_overview(
				self.company, "2027-01-15", "2027-01-31", "2026-12-01", "2026-12-31"
			)
			alone = dashboard.farm_overview(self.company, "2027-01-15", "2027-01-31")

		self.assertEqual(
			result["period"],
			{"from_date": "2027-01-15", "to_date": "2027-01-31", "as_of": "2027-01-25", "is_past": False},
		)
		cards = result["cards"]
		self.assertEqual(
			self._values(cards, "value"),
			{
				"placed": 0,
				"deaths": 2,
				# 2 deaths of the 497 alive on 01-14
				"mortality_pct": 0.4,
				"sold": 100,
				"revenue": 500,
				"inputs_bought": 0,
				"profit_completed": 0,
				"alive": 395,
				"active_batches": 1,
				# the Selling batch still holds its grow side
				"sides_occupied": 1,
				"moves_due": 0,
			},
		)
		self.assertEqual(
			self._values(cards, "prev"),
			{
				"placed": 500,
				"deaths": 3,
				"mortality_pct": 0.6,
				"sold": 0,
				"revenue": 0,
				"inputs_bought": 0,
				"profit_completed": None,
				"alive": 497,
				"active_batches": 1,
				"sides_occupied": 1,
				"moves_due": None,
			},
		)
		self.assertEqual(cards["sides_occupied"]["total"], 4)

		self.assertEqual(self._values(alone["cards"], "value"), self._values(cards, "value"))
		self.assertEqual(set(self._values(alone["cards"], "prev").values()), {None})
		json.dumps(result)

		# a past period has no moves due (spec §4.3)
		with freeze_time("2027-01-25 12:00:00"):
			past = dashboard.farm_overview(self.company, "2026-12-01", "2026-12-31")
		self.assertIsNone(past["cards"]["moves_due"]["value"])

	def test_moves_due_counts_the_company_batches_due(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-27 12:00:00"):
			early = dashboard.farm_overview(self.company, "2026-12-27", "2027-01-02")
		# the brooder move is due from 2026-12-28; another company's due batch is not ours
		bare_batch("T-DASH-DUE", "2026-11-01", company=other_company())
		with freeze_time("2026-12-28 12:00:00"):
			due = dashboard.farm_overview(self.company, "2026-12-27", "2027-01-02")
		self.assertEqual(early["cards"]["moves_due"], {"value": 0, "prev": None})
		self.assertEqual(due["cards"]["moves_due"], {"value": 1, "prev": None})

	def test_profit_completed_only_counts_batches_ended_in_period(self):
		self._seed()
		# selling the 395 left sells the batch out on 2027-01-23
		self._sell_rest(395, "2027-01-23")
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_ended_on"), getdate("2027-01-23"))
		# a batch running through January earns nothing for the card
		bare_batch("T-DASH-RUN", "2026-12-15")

		with freeze_time("2027-02-27 12:00:00"):
			january = dashboard.farm_overview(self.company, "2027-01-01", "2027-01-31")
			december = dashboard.farm_overview(self.company, "2026-12-01", "2026-12-31")
			february = dashboard.farm_overview(self.company, "2027-02-01", "2027-02-28")

		# whole-life revenue (100 + 395 birds at 5) less the 500 the chicks cost
		self.assertEqual(january["cards"]["profit_completed"]["value"], 1975)
		self.assertEqual(december["cards"]["profit_completed"]["value"], 0)
		self.assertEqual(february["cards"]["profit_completed"]["value"], 0)

	def test_charts_zero_filled_by_grouping(self):
		self._seed()
		with freeze_time("2027-01-25 12:00:00"):
			weekly = dashboard.farm_overview(self.company, "2027-01-01", "2027-01-31", grouping="week")
			daily = dashboard.farm_overview(self.company, "2027-01-01", "2027-01-31", grouping="day")
			monthly = dashboard.farm_overview(self.company, "2027-01-01", "2027-01-31", grouping="month")
		with freeze_time("2027-06-01 12:00:00"):
			quarterly = dashboard.farm_overview(self.company, "2027-02-10", "2027-05-31", grouping="quarter")

		charts = weekly["charts"]
		# weeks start on Sunday; the first one is the Sunday on or before 2027-01-01, the last holds
		# today (2027-01-25): the week of 2027-01-31 is still to come, so it has no point
		sundays = ["2026-12-27", "2027-01-03", "2027-01-10", "2027-01-17", "2027-01-24"]
		self.assertEqual(
			charts["deaths"], [{"period": s, "value": 2 if s == "2027-01-17" else 0} for s in sundays]
		)
		self.assertEqual(
			charts["sold"],
			[
				{
					"period": s,
					"qty": 100 if s == "2027-01-17" else 0,
					"revenue": 500 if s == "2027-01-17" else 0,
				}
				for s in sundays
			],
		)
		self.assertEqual(charts["inputs"], [{"period": s, "amount": 0} for s in sundays])
		# end of each week, never past today
		self.assertEqual(
			charts["alive"],
			[{"period": s, "value": v} for s, v in zip(sundays, [497, 497, 497, 395, 395], strict=True)],
		)

		self.assertEqual(len(daily["charts"]["deaths"]), 25)
		self.assertEqual(daily["charts"]["deaths"][0]["period"], "2027-01-01")
		by_day = {row["period"]: row["value"] for row in daily["charts"]["alive"]}
		self.assertEqual((by_day["2027-01-21"], by_day["2027-01-22"], by_day["2027-01-25"]), (497, 395, 395))
		self.assertNotIn("2027-01-26", by_day)
		self.assertEqual(monthly["charts"]["deaths"], [{"period": "2027-01-01", "value": 2}])
		self.assertEqual(
			[row["period"] for row in quarterly["charts"]["deaths"]], ["2027-01-01", "2027-04-01"]
		)
		json.dumps(weekly)

	def test_charts_ignore_flows_after_today(self):
		# the seeded deaths and sale (2027-01-17..22) are after this "today": they have no bucket yet
		self._seed()
		with freeze_time("2027-01-12 12:00:00"):
			charts = dashboard.farm_overview(self.company, "2027-01-01", "2027-01-31", grouping="week")[
				"charts"
			]
		self.assertEqual(
			[row["period"] for row in charts["deaths"]], ["2026-12-27", "2027-01-03", "2027-01-10"]
		)
		self.assertEqual(sum(row["value"] for row in charts["deaths"]), 0)
		self.assertEqual(sum(row["qty"] for row in charts["sold"]), 0)

	def test_unknown_grouping_refused(self):
		self.assertRaises(
			frappe.ValidationError,
			dashboard.farm_overview,
			self.company,
			"2026-12-01",
			"2026-12-31",
			grouping="year",
		)

	def test_housing_past_period(self):
		self._seed()
		grow_side = history.stays(CODE)[1]["location"]
		with freeze_time("2027-01-25 12:00:00"):
			past = dashboard.farm_overview(self.company, "2027-01-01", "2027-01-20")
			current = dashboard.farm_overview(self.company, "2027-01-25", "2027-01-31")

		self.assertEqual(
			[(h["house"], h["role"]) for h in past["housing"]],
			[("T-Brooder House - _TC", "T-Brooder"), ("T-Grow House - _TC", "T-Grow House")],
		)
		self.assertEqual(
			[[s["side"] for s in h["sides"]] for h in past["housing"]],
			[sorted(self.setup["brooder_slots"]), sorted(self.setup["grow_slots"])],
		)
		sides = {s["side"]: s for h in past["housing"] for s in h["sides"]}
		# Selling since 2027-01-19, the batch still holds its grow side
		self.assertEqual((sides[grow_side]["batch"], sides[grow_side]["occupied"]), (CODE, True))
		self.assertEqual({s["occupied"] for side, s in sides.items() if side != grow_side}, {False})
		self.assertEqual({s["batch"] for side, s in sides.items() if side != grow_side}, {None})
		self.assertEqual({s["resting_days"] for s in sides.values()}, {None})

		sides = {s["side"]: s for h in current["housing"] for s in h["sides"]}
		self.assertEqual((sides[grow_side]["batch"], sides[grow_side]["resting_days"]), (CODE, None))
		for side, s in sides.items():
			if side == grow_side:
				continue
			emptied = frappe.db.get_value("Warehouse", side, "livestock_last_emptied_on")
			self.assertEqual(s["resting_days"], date_diff("2027-01-25", emptied))
		# the brooder side the batch left on 2026-12-29
		brooder_side = history.stays(CODE)[0]["location"]
		self.assertEqual(sides[brooder_side]["resting_days"], 27)

	def test_mortality_pct_empty_farm_is_zero(self):
		with freeze_time("2026-12-04 12:00:00"):
			result = dashboard.farm_overview(self.company, "2026-12-04", "2026-12-04", grouping="day")
		self.assertEqual(result["cards"]["mortality_pct"]["value"], 0)
		self.assertEqual((result["cards"]["alive"]["value"], result["cards"]["placed"]["value"]), (0, 0))

	def _overview_queries(self, grouping):
		with freeze_time("2026-12-31 12:00:00"):
			with mock.patch.object(frappe.db, "sql", wraps=frappe.db.sql) as spy:
				dashboard.farm_overview(
					self.company, "2026-12-01", "2026-12-31", "2026-11-01", "2026-11-30", grouping
				)
			return spy.call_count

	def test_overview_query_count_does_not_grow(self):
		# a batch that ends in the range, so the profit_completed path is counted
		bare_batch("T-DASH-ENDED", "2026-10-01", "Completed", ended_on="2026-12-10")
		days = ("2026-12-01", "2026-12-02", "2026-12-03")
		for day in days:
			receive_chicks(100, day, rate=1.0)
			for slot in self.setup["brooder_slots"]:
				frappe.db.set_value("Warehouse", slot, "livestock_occupied_by", None)
			if day == days[0]:
				self._overview_queries("day")  # warm the caches
				one = self._overview_queries("day")
		three = self._overview_queries("day")
		weekly = self._overview_queries("week")
		self.assertEqual(one, three)
		self.assertEqual(three, weekly)

	def test_housing_hides_batches_the_user_cannot_read(self):
		receive_chicks(500, "2026-12-01")
		other = frappe.db.get_value("Project", {"project_name": "T-DASH-READABLE"}) or (
			frappe.get_doc({"doctype": "Project", "project_name": "T-DASH-READABLE", "company": self.company})
			.insert(ignore_permissions=True)
			.name
		)
		user = make_fenced_user("lv-dash-restricted@example.com", ["Projects User"], [("Project", other)])

		with as_user(user), freeze_time("2026-12-04 12:00:00"):
			result = dashboard.farm_overview(self.company, "2026-12-01", "2026-12-04")

		self.assertNotIn(CODE, json.dumps(result))
		occupied = [s for h in result["housing"] for s in h["sides"] if s["occupied"]]
		self.assertEqual(len(occupied), 1)
		self.assertEqual((occupied[0]["batch"], occupied[0]["resting_days"]), (None, None))
		self.assertEqual(result["cards"]["sides_occupied"]["value"], 1)

	# --- writes: log deaths and confirm moves (spec §13) ---

	def _today_object(self, on):
		period = dashboard._period(on, on)
		return dashboard._batch_object(CODE, period, period_flows([CODE], on, on))

	def _death_rows(self):
		return frappe.get_all(
			"Livestock Mortality Log",
			filters={"parenttype": "Job Card", "parent": ["in", self._cards()]},
			fields=["date", "qty", "reason", "request_key"],
		)

	def _cards(self):
		return frappe.get_all("Job Card", filters={"project": CODE}, pluck="name")

	def test_log_deaths_growing_and_selling(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-03 12:00:00"):
			result = dashboard.log_deaths(CODE, 3, "k-grow", "2026-12-03", "heat")
			expected = self._today_object("2026-12-03")
		self.assertEqual(result, expected)
		self.assertEqual((result["as_of"]["alive"], result["as_of"]["deaths"]), (497, 3))
		self.assertEqual(
			[(str(r.date), r.qty, r.reason, r.request_key) for r in self._death_rows()],
			[("2026-12-03", 3, "heat", "k-grow")],
		)
		json.dumps(result)

		for on in ("2026-12-29", "2027-01-19"):
			with freeze_time(f"{on} 12:00:00"):
				stage_change.confirm(CODE, on)
		with freeze_time("2027-01-22 12:00:00"):
			# posting_date defaults to today
			result = dashboard.log_deaths(CODE, 2, "k-sell", reason="found dead")
		issues = frappe.get_all(
			"Stock Entry",
			filters={"project": CODE, "purpose": "Material Issue", "docstatus": 1},
			fields=["posting_date", "remarks", "livestock_request_key"],
		)
		self.assertEqual(
			[(str(i.posting_date), i.remarks, i.livestock_request_key) for i in issues],
			[("2027-01-22", "found dead", "k-sell")],
		)
		self.assertEqual((result["as_of"]["status"], result["as_of"]["deaths"]), ("Selling", 5))

	def test_log_deaths_refusals(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		cases = (
			(0, None, "Deaths must be more than 0"),
			(2.5, None, "Deaths must be a whole number"),
			("2.5", None, "Deaths must be a whole number"),
			(501, None, "Only 500 birds are alive in batch"),
			(1, "2026-12-11", "Deaths cannot be logged for a future date"),
			# week 1 (12-01..12-07) has elapsed and closes before the death is placed
			(1, "2026-12-04", "Week 1 is already closed"),
			(1, "4/12/2026", "YYYY-MM-DD"),
		)
		with freeze_time("2026-12-10 12:00:00"):
			for n, (qty, on, message) in enumerate(cases):
				with self.subTest(qty=qty, on=on):
					with self.assertRaisesRegex(frappe.ValidationError, message):
						dashboard.log_deaths(CODE, qty, f"k-refused-{n}", on)
			frappe.db.set_value("Project", CODE, "livestock_status", "Completed")
			with self.assertRaisesRegex(frappe.ValidationError, f"Batch {CODE} is not active"):
				dashboard.log_deaths(CODE, 1, "k-completed")
		self.assertEqual(self._death_rows(), [])

	def test_log_deaths_same_key_once(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		other = bare_batch("T-DASH-KEY", "2026-11-20")
		with freeze_time("2026-12-03 12:00:00"):
			first = dashboard.log_deaths(CODE, 3, "k-once", "2026-12-03")
			again = dashboard.log_deaths(CODE, 3, "k-once", "2026-12-03")
			self.assertEqual(again, first)
			self.assertEqual(len(self._death_rows()), 1)
			for call in (
				lambda: dashboard.log_deaths(other, 3, "k-once"),
				lambda: dashboard.log_deaths(CODE, 4, "k-once"),
				lambda: dashboard.confirm_move(CODE, "2026-12-03", "k-once"),
			):
				self.assertRaisesRegex(frappe.ValidationError, "already used for a different request", call)
			for key in ("", " ", "x" * 101):
				self.assertRaisesRegex(
					frappe.ValidationError, "request key of 1 to 100", dashboard.log_deaths, CODE, 1, key
				)
		self.assertEqual(len(self._death_rows()), 1)
		self.assertEqual(self._today_object("2026-12-03")["as_of"]["deaths"], 3)

	def test_log_deaths_selling_same_key_once(self):
		run_to_selling(500, "2026-12-01", "2026-12-29", "2027-01-19")
		with freeze_time("2027-01-22 12:00:00"):
			first = dashboard.log_deaths(CODE, 2, "k-sell-once")
			again = dashboard.log_deaths(CODE, 2, "k-sell-once")
		self.assertEqual(again, first)
		self.assertEqual(
			frappe.db.count("Stock Entry", {"project": CODE, "purpose": "Material Issue", "docstatus": 1}), 1
		)

	def test_keyed_material_issue_can_be_amended_in_the_desk(self):
		run_to_selling(500, "2026-12-01", "2026-12-29", "2027-01-19")
		with freeze_time("2027-01-22 12:00:00"):
			dashboard.log_deaths(CODE, 2, "k-amend")
			name = frappe.db.get_value("Stock Entry", {"livestock_request_key": "k-amend"})
			issue = frappe.get_doc("Stock Entry", name)
			issue.cancel()
			amended = frappe.copy_doc(issue)
			amended.amended_from = issue.name
			amended.docstatus = 0
			amended.insert(ignore_permissions=True)
			amended.submit()
		self.assertFalse(amended.livestock_request_key)
		self.assertEqual(frappe.db.get_value("Stock Entry", name, "livestock_request_key"), "k-amend")

	def test_log_deaths_same_key_other_date_refused(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-03 12:00:00"):
			dashboard.log_deaths(CODE, 3, "k-date", "2026-12-02")
			self.assertRaisesRegex(
				frappe.ValidationError,
				"already used for a different request",
				dashboard.log_deaths,
				CODE,
				3,
				"k-date",
				"2026-12-03",
			)
		self.assertEqual(len(self._death_rows()), 1)

	def _buy_feed(self, qty, on):
		with freeze_time(f"{on} 09:00:00"):
			receipt = frappe.get_doc(
				{
					"doctype": "Purchase Receipt",
					"company": self.company,
					"supplier": self.setup["supplier"],
					"posting_date": on,
					"set_posting_time": 1,
					"items": [{"item_code": "T-Feed", "qty": qty, "rate": 20, "project": CODE}],
				}
			)
			receipt.insert(ignore_permissions=True)
			receipt.submit()

	def test_move_preview_matches_desk(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		self._buy_feed(10, "2026-12-20")
		with freeze_time("2026-12-27 12:00:00"):
			self.assertIsNone(dashboard.move_preview(CODE))
		frappe.db.set_value("Warehouse", self.setup["grow_slots"][0], "livestock_occupied_by", "T-DASH-ELSE")
		for on, overdue in (("2026-12-28", False), ("2026-12-31", True)):
			with freeze_time(f"{on} 12:00:00"):
				dashboard.log_deaths(CODE, 1, f"k-preview-{on}", on)
				preview = dashboard.move_preview(CODE)
				desk = stage_change.move_preview(CODE, on)
			self.assertEqual(
				preview,
				{
					"from_stage": desk["from_item"],
					"to_stage": desk["to_item"],
					"next_role": desk["next_role"],
					"due_on": "2026-12-28",
					"overdue": overdue,
					"alive": desk["alive"],
					"stage_deaths": desk["stage_deaths"],
					"inputs": [
						{
							"item_code": row["item_code"],
							"item_name": frappe.db.get_value("Item", row["item_code"], "item_name"),
							"qty": row["qty"],
							"uom": row["uom"],
						}
						for row in desk["inputs"]
					],
					"free_sides": desk["free_slots"],
					"suggested_side": desk["suggested_slot"],
				},
			)
			json.dumps(preview)
		self.assertEqual(
			(preview["from_stage"], preview["to_stage"]), ("T-Day-Old Chick", "T-Broiler Grower")
		)
		self.assertEqual((preview["alive"], preview["stage_deaths"]), (498, 2))
		self.assertEqual([(r["item_code"], r["qty"]) for r in preview["inputs"]], [("T-Feed", 10)])
		self.assertEqual(set(preview["free_sides"]), set(self.setup["grow_slots"][1:]))
		self.assertIn(preview["suggested_side"], preview["free_sides"])

	def _manufactures(self):
		return frappe.get_all(
			"Stock Entry",
			filters={"project": CODE, "purpose": "Manufacture", "docstatus": 1},
			fields=["name", "posting_date", "livestock_request_key"],
		)

	def test_confirm_move_books_and_is_idempotent(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		side = self.setup["grow_slots"][-1]
		with freeze_time("2026-12-29 12:00:00"):
			first = dashboard.confirm_move(CODE, "2026-12-28", "k-move", side)
			again = dashboard.confirm_move(CODE, "2026-12-28", "k-move", side)
			expected = self._today_object("2026-12-29")
			self.assertRaisesRegex(
				frappe.ValidationError,
				"already used for a different request",
				dashboard.log_deaths,
				CODE,
				1,
				"k-move",
			)
		self.assertEqual(first, expected)
		self.assertEqual(again, first)
		self.assertEqual(
			[(str(e.posting_date), e.livestock_request_key) for e in self._manufactures()],
			[("2026-12-28", "k-move")],
		)
		self.assertEqual((first["as_of"]["location"], first["as_of"]["move_due"]), (side, False))
		self.assertEqual(frappe.db.get_value("Warehouse", side, "livestock_occupied_by"), CODE)

		# the move to selling takes no side
		with freeze_time("2027-01-19 12:00:00"):
			self.assertRaisesRegex(
				frappe.ValidationError,
				"takes no side",
				dashboard.confirm_move,
				CODE,
				"2027-01-19",
				"k-sell-side",
				side,
			)
			result = dashboard.confirm_move(CODE, "2027-01-19", "k-sell")
		self.assertEqual(result["as_of"]["status"], "Selling")
		self.assertEqual(len(self._manufactures()), 2)

	def test_confirm_move_refusals(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-20 12:00:00"):
			with self.assertRaisesRegex(frappe.ValidationError, f"No move is due for batch {CODE}"):
				dashboard.confirm_move(CODE, "2026-12-20", "k-early", self.setup["grow_slots"][0])
		with freeze_time("2026-12-29 12:00:00"):
			cases = (
				("2026-12-30", self.setup["grow_slots"][0], "cannot be booked for a future date"),
				("2026-12-29", None, "Choose a side"),
				("2026-12-29", self.setup["brooder_slots"][1], "is not a free side"),
				("29-12-2026", self.setup["grow_slots"][0], "YYYY-MM-DD"),
			)
			for n, (on, side, message) in enumerate(cases):
				with self.subTest(on=on, side=side):
					with self.assertRaisesRegex(frappe.ValidationError, message):
						dashboard.confirm_move(CODE, on, f"k-refused-{n}", side)
			taken = self.setup["grow_slots"][0]
			frappe.db.set_value("Warehouse", taken, "livestock_occupied_by", "T-DASH-ELSE")
			with self.assertRaisesRegex(frappe.ValidationError, "is not a free side"):
				dashboard.confirm_move(CODE, "2026-12-29", "k-taken", taken)
		self.assertEqual(self._manufactures(), [])
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 0)

	def test_writes_refused_for_read_only_user(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		reporter = make_fenced_user("lv-dash-reporter@example.com", ["Accounts User"])
		# the desk's roles, but only read access to this batch
		reader = make_fenced_user(
			"lv-dash-reader@example.com", ["Manufacturing User", "Stock User", "Stock Manager"]
		)
		for user in (reporter, reader):
			frappe.share.add("Project", CODE, user, read=1, write=0)
		with freeze_time("2026-12-29 12:00:00"):
			for user in (reporter, reader):
				with as_user(user):
					dashboard.batch_detail(CODE, "2026-12-29", "2026-12-29")  # may read
					for call in (
						lambda: dashboard.log_deaths(CODE, 1, "k-denied"),
						lambda: dashboard.move_preview(CODE),
						lambda: dashboard.confirm_move(
							CODE, "2026-12-29", "k-denied-move", self.setup["grow_slots"][0]
						),
					):
						self.assertRaises(frappe.PermissionError, call)
		self.assertEqual(self._death_rows(), [])
		self.assertEqual(self._manufactures(), [])
