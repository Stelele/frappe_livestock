import json
from unittest import mock

import frappe
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.tests.permission_test_utils import as_user, make_company_fenced_user, make_fenced_user
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time

from frappe_livestock.api import dashboard
from frappe_livestock.livestock import history, housing, selling, stage_change
from frappe_livestock.livestock.metrics import batch_metrics
from frappe_livestock.tests.factories import (
	_demo_png,
	bare_batch,
	make_broiler_setup,
	other_company,
	receive_chicks,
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

		self.assertIn(CODE, self._codes(mine))
		self.assertNotIn(theirs, self._codes(mine))
		self.assertNotIn(theirs, json.dumps(mine))
		self.assertNotIn(theirs, json.dumps(detail))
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
