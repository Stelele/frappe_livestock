from unittest.mock import patch

import frappe
from erpnext.tests.utils import ERPNextTestSuite
from frappe.tests.classes.context_managers import freeze_time
from frappe.utils import flt, get_datetime

from frappe_livestock.api import batch as batch_api
from frappe_livestock.livestock import housing, stage_change
from frappe_livestock.livestock.week_cards import close_card
from frappe_livestock.tests.factories import make_broiler_setup, receive_chicks

CODE = "T-BRL-2026-12-01"


class TestStageChange(ERPNextTestSuite):
	def setUp(self):
		self.setup = make_broiler_setup()
		for slot in self.setup["brooder_slots"] + self.setup["grow_slots"]:
			frappe.db.set_value(
				"Warehouse", slot, {"livestock_occupied_by": None, "livestock_last_emptied_on": "2026-11-01"}
			)
		frappe.db.set_value(
			"Project", {"livestock_status": ["in", ["Growing", "Selling"]]}, "livestock_status", "Completed"
		)
		self.brooder = self.setup["brooder_slots"][0]
		# as after_migrate does on a live site: slot workstations take a same-day handover
		housing.ensure_all_slot_workstations(self.setup["company"])

	def _card(self, project, week):
		return frappe.db.get_value("Job Card", {"project": project, "livestock_week": week}, "name")

	def _log_deaths(self, week, qty, on):
		card = frappe.get_doc("Job Card", self._card(CODE, week))
		card.append("livestock_mortality", {"date": on, "qty": qty, "reason": "test"})
		card.save(ignore_permissions=True)

	def _batch_with_deaths(self):
		receive_chicks(500, "2026-12-01")
		self._log_deaths(1, 3, "2026-12-03")
		# ERPNext only accepts a later week's card once the earlier weeks are done (as the scheduler does)
		close_card(self._card(CODE, 1))
		close_card(self._card(CODE, 2))
		self._log_deaths(3, 2, "2026-12-16")

	def _wo(self, stage_item):
		return frappe.db.get_value("Work Order", {"project": CODE, "production_item": stage_item}, "name")

	def _confirm(self, on, slot=None):
		with freeze_time(f"{on} 12:00:00"):
			return stage_change.confirm(CODE, on, slot)

	def _fg(self, entry):
		(row,) = [r for r in entry.items if r.is_finished_item]
		return row

	def _prior_grow_flock(self, qty, placement, moved_on, grow_slot, weeks):
		"""A flock moved into `grow_slot` and its grow weeks closed, leaving real logs there."""
		receipt = receive_chicks(qty, placement)
		project = frappe.db.get_value(
			"Purchase Receipt Item", {"parent": receipt, "project": ["is", "set"]}, "project"
		)
		with freeze_time(f"{moved_on} 12:00:00"):
			stage_change.confirm(project, moved_on, grow_slot)
		for week in weeks:
			card = frappe.db.get_value(
				"Job Card", {"project": project, "livestock_week": week, "docstatus": 0}, "name"
			)
			if card:
				close_card(card)
		return project

	def test_not_due_before_last_week(self):
		self._batch_with_deaths()
		self.assertEqual(stage_change.due_batches("2026-12-20"), [])
		(due,) = stage_change.due_batches("2026-12-28")
		self.assertEqual(due["project"], CODE)
		self.assertEqual(due["stage_idx"], 0)
		self.assertEqual((due["from_item"], due["to_item"]), ("T-Day-Old Chick", "T-Broiler Grower"))
		self.assertEqual(str(due["expected_date"]), "2026-12-28")
		self.assertEqual(due["next_role"], "T-Grow House")
		self.assertIn(due["suggested_slot"], self.setup["grow_slots"])

	def test_confirm_converts_with_loss_equal_to_deaths(self):
		self._batch_with_deaths()
		name = self._confirm("2026-12-29")

		entry = frappe.get_doc("Stock Entry", name)
		self.assertEqual((entry.docstatus, entry.purpose), (1, "Manufacture"))
		self.assertEqual(entry.process_loss_qty, 5)
		fg = self._fg(entry)
		self.assertEqual((fg.item_code, fg.qty, fg.batch_no), ("T-Broiler Grower", 495, f"{CODE}-S1"))
		self.assertIn(fg.t_warehouse, self.setup["grow_slots"])
		consumed = [r for r in entry.items if r.item_code == "T-Day-Old Chick"]
		self.assertEqual([(r.qty, r.batch_no) for r in consumed], [(500, f"{CODE}-DOC")])

		self.assertEqual(
			frappe.db.get_value(
				"Warehouse", self.brooder, ["livestock_occupied_by", "livestock_last_emptied_on"]
			),
			(None, frappe.utils.getdate("2026-12-29")),
		)
		self.assertEqual(frappe.db.get_value("Warehouse", fg.t_warehouse, "livestock_occupied_by"), CODE)
		project = frappe.get_doc("Project", CODE)
		self.assertEqual((project.livestock_stage_idx, project.livestock_slot), (1, fg.t_warehouse))

		next_wo = frappe.get_doc("Work Order", self._wo("T-Broiler"))
		self.assertEqual(next_wo.docstatus, 1)
		self.assertEqual(next_wo.qty, 495)
		self.assertEqual(next_wo.source_warehouse, fg.t_warehouse)
		self.assertEqual({r.source_warehouse for r in next_wo.required_items}, {fg.t_warehouse})
		self.assertEqual([op.operation for op in next_wo.operations], [f"T-Broiler W0{w}" for w in (5, 6, 7)])
		self.assertEqual({op.workstation for op in next_wo.operations}, {fg.t_warehouse})
		self.assertEqual(frappe.db.get_value("Job Card", self._card(CODE, 5), "for_quantity"), 495)

	def test_confirm_with_zero_deaths_has_zero_loss(self):
		receive_chicks(500, "2026-12-01")
		entry = frappe.get_doc("Stock Entry", self._confirm("2026-12-29"))
		self.assertEqual(entry.process_loss_qty, 0)
		self.assertEqual(self._fg(entry).qty, 500)

	def test_feed_consumed_into_valuation(self):
		receive_chicks(500, "2026-12-01", rate=1.0)
		with freeze_time("2026-12-10 12:00:00"):
			receipt = frappe.get_doc(
				{
					"doctype": "Purchase Receipt",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"posting_date": "2026-12-10",
					"set_posting_time": 1,
					"items": [{"item_code": "T-Feed", "qty": 10, "rate": 20, "project": CODE}],
				}
			)
			receipt.insert(ignore_permissions=True)
			receipt.submit()
		self.assertEqual(receipt.items[0].warehouse, self.brooder)

		entry = frappe.get_doc("Stock Entry", self._confirm("2026-12-29"))
		feed = [r for r in entry.items if r.item_code == "T-Feed"]
		self.assertEqual([(r.qty, r.s_warehouse) for r in feed], [(10, self.brooder)])
		fg = self._fg(entry)
		value = frappe.db.get_value(
			"Stock Ledger Entry",
			{"voucher_no": entry.name, "item_code": "T-Broiler Grower", "is_cancelled": 0},
			"stock_value_difference",
		)
		self.assertAlmostEqual(flt(value), 500 + 200, places=2)
		self.assertAlmostEqual(flt(fg.amount), 700, places=2)
		self.assertEqual(
			flt(frappe.db.get_value("Bin", {"item_code": "T-Feed", "warehouse": self.brooder}, "actual_qty")),
			0,
		)

	def test_final_confirm_sets_selling(self):
		self._batch_with_deaths()
		self._confirm("2026-12-29")
		grow_slot = frappe.db.get_value("Project", CODE, "livestock_slot")
		name = self._confirm("2027-01-19")

		project = frappe.get_doc("Project", CODE)
		self.assertEqual(project.livestock_status, "Selling")
		self.assertFalse(project.livestock_slot)
		self.assertEqual(project.livestock_stage_idx, 2)
		fg = self._fg(frappe.get_doc("Stock Entry", name))
		self.assertEqual(
			(fg.item_code, fg.qty, fg.batch_no, fg.t_warehouse),
			("T-Broiler", 495, f"{CODE}-S2", self.setup["selling_warehouse"]),
		)
		self.assertEqual(frappe.db.get_value("Warehouse", grow_slot, "livestock_occupied_by"), CODE)
		self.assertEqual(stage_change.due_batches("2027-02-01"), [])

	def test_confirm_without_free_slot_rolls_back(self):
		receive_chicks(500, "2026-12-01")
		for slot in self.setup["grow_slots"]:
			frappe.db.set_value("Warehouse", slot, "livestock_occupied_by", "T-Someone Else")
		(due,) = stage_change.due_batches("2026-12-28")
		self.assertIsNone(due["suggested_slot"])

		with self.assertRaises(frappe.ValidationError):
			self._confirm("2026-12-29")
		wo = self._wo("T-Broiler Grower")
		self.assertFalse(frappe.db.exists("Stock Entry", {"work_order": wo, "purpose": "Manufacture"}))
		self.assertEqual(frappe.db.get_value("Job Card", self._card(CODE, 1), "docstatus"), 0)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 0)

	def test_backdated_move_to_a_named_side_with_later_history_is_refused(self):
		receive_chicks(500, "2026-12-01")
		grow_a, grow_b = self.setup["grow_slots"]
		# the prior flock left the side, but its first grow week still runs to 2026-12-30
		self._prior_grow_flock(300, "2026-11-26", "2026-12-24", grow_a, (5,))
		frappe.db.set_value("Warehouse", grow_a, "livestock_occupied_by", None)
		wo = self._wo("T-Broiler Grower")
		booked = frappe.db.count("Stock Entry", {"work_order": wo, "purpose": "Manufacture"})

		with self.assertRaises(frappe.ValidationError) as ctx:
			self._confirm("2026-12-29", grow_a)

		message = str(ctx.exception)
		self.assertIn(grow_a, message)
		self.assertIn("2026-12-29", message)
		# nothing booked: no entry, cards back open, the batch has not moved
		self.assertEqual(frappe.db.count("Stock Entry", {"work_order": wo, "purpose": "Manufacture"}), booked)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 0)
		self.assertEqual(frappe.db.get_value("Job Card", self._card(CODE, 1), "docstatus"), 0)

		# the same move into the clean side books
		name = self._confirm("2026-12-29", grow_b)
		self.assertEqual(frappe.db.get_value("Stock Entry", name, "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_slot"), grow_b)

	def test_api_needs_manufacturing_or_stock_role(self):
		receive_chicks(500, "2026-12-01")
		frappe.set_user("Guest")
		try:
			self.assertRaises(frappe.PermissionError, batch_api.confirm_stage_change, CODE, "2026-12-29")
		finally:
			frappe.set_user("Administrator")
		with freeze_time("2026-12-29 12:00:00"):
			name = batch_api.confirm_stage_change(CODE, "2026-12-29")
		self.assertEqual(frappe.db.get_value("Stock Entry", name, "docstatus"), 1)

	def test_early_confirm_in_week_3(self):
		receive_chicks(500, "2026-12-01")
		self._log_deaths(1, 3, "2026-12-03")
		close_card(self._card(CODE, 1))
		close_card(self._card(CODE, 2))
		self._log_deaths(3, 2, "2026-12-16")

		entry = frappe.get_doc("Stock Entry", self._confirm("2026-12-17"))

		self.assertEqual(entry.docstatus, 1)
		self.assertEqual(entry.process_loss_qty, 5)
		self.assertEqual(self._fg(entry).qty, 495)
		wo = self._wo("T-Broiler Grower")
		# ERPNext also keeps an empty time-log row per card; only the written logs carry times
		logs = frappe.get_all(
			"Job Card Time Log",
			filters={
				"parent": ["in", frappe.get_all("Job Card", {"work_order": wo}, pluck="name")],
				"from_time": ["is", "set"],
			},
			fields=["from_time", "to_time"],
			order_by="from_time",
		)
		self.assertEqual(len(logs), 4)
		move = get_datetime("2026-12-17 23:59:59")
		self.assertTrue(all(get_datetime(log.to_time) <= move for log in logs))
		# week 4 had not begun: a zero-length log at the move instant
		self.assertEqual((get_datetime(logs[-1].from_time), get_datetime(logs[-1].to_time)), (move, move))

	def test_released_slot_reusable_same_day(self):
		receive_chicks(500, "2026-12-01")
		# moved mid-week 4: the old batch's last log runs to the end of the handover day
		self._confirm("2026-12-24")
		self.assertFalse(frappe.db.get_value("Warehouse", self.brooder, "livestock_occupied_by"))
		# make side B unattractive so the new batch lands in the just-released side A
		frappe.db.set_value("Warehouse", self.setup["brooder_slots"][1], "livestock_occupied_by", "T-Other")

		with freeze_time("2026-12-24 12:00:00"):
			receive_chicks(300, "2026-12-24")
			new = "T-BRL-2026-12-24"
			self.assertEqual(frappe.db.get_value("Project", new, "livestock_slot"), self.brooder)
			card = self._card(new, 1)
			close_card(card)
		self.assertEqual(frappe.db.get_value("Job Card", card, "docstatus"), 1)

	def test_failure_after_cards_closed_rolls_back(self):
		self._batch_with_deaths()
		open_cards = frappe.get_all(
			"Job Card", {"work_order": self._wo("T-Broiler Grower"), "docstatus": 0}, pluck="name"
		)
		self.assertTrue(open_cards)
		occupants = {
			slot: frappe.db.get_value("Warehouse", slot, "livestock_occupied_by")
			for slot in self.setup["brooder_slots"] + self.setup["grow_slots"]
		}

		with patch.object(stage_change, "_start_next_stage", side_effect=frappe.ValidationError("boom")):
			with self.assertRaises(frappe.ValidationError):
				self._confirm("2026-12-29")

		self.assertEqual({frappe.db.get_value("Job Card", c, "docstatus") for c in open_cards}, {0})
		self.assertFalse(
			frappe.db.exists(
				"Stock Entry", {"work_order": self._wo("T-Broiler Grower"), "purpose": "Manufacture"}
			)
		)
		self.assertFalse(frappe.db.exists("Batch", f"{CODE}-S1"))
		for slot, occupant in occupants.items():
			self.assertEqual(frappe.db.get_value("Warehouse", slot, "livestock_occupied_by"), occupant)
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 0)

	def test_template_edit_mid_batch_keeps_old_boms_usable(self):
		receive_chicks(500, "2026-12-01")
		tpl = frappe.get_doc("Livestock Template", self.setup["template"])
		old = [s.bom for s in tpl.stages]
		self.addCleanup(frappe.clear_document_cache, "Livestock Template", tpl.name)
		# both stages change shape, so both BOMs the batch's Work Orders use are superseded
		tpl.stages[0].end_week = 3
		tpl.stages[1].start_week = 4
		tpl.save()
		tpl.reload()
		self.assertNotEqual(old, [s.bom for s in tpl.stages])
		for bom in old:
			self.assertEqual(frappe.db.get_value("BOM", bom, ["is_default", "is_active"]), (0, 1))

		self._confirm("2026-12-29")
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 1)
		self.assertEqual(frappe.db.get_value("Work Order", self._wo("T-Broiler"), "docstatus"), 1)

	def _buy_feed(self, qty, on):
		with freeze_time(f"{on} 09:00:00"):
			receipt = frappe.get_doc(
				{
					"doctype": "Purchase Receipt",
					"company": self.setup["company"],
					"supplier": self.setup["supplier"],
					"posting_date": on,
					"set_posting_time": 1,
					"items": [{"item_code": "T-Feed", "qty": qty, "rate": 20, "project": CODE}],
				}
			)
			receipt.insert(ignore_permissions=True)
			receipt.submit()

	def _feed_in(self, warehouse):
		return flt(frappe.db.get_value("Bin", {"item_code": "T-Feed", "warehouse": warehouse}, "actual_qty"))

	def test_backdated_confirm_moves_later_feed_to_new_slot(self):
		receive_chicks(500, "2026-12-01")
		self._buy_feed(10, "2026-12-20")
		# feed bought on day 30 for the grow house, before the owner records the day-29 move
		self._buy_feed(5, "2026-12-30")
		grow = self.setup["grow_slots"][0]
		with freeze_time("2026-12-30 12:00:00"):
			name = stage_change.confirm(CODE, "2026-12-29", grow)

		entry = frappe.get_doc("Stock Entry", name)
		self.assertEqual(
			[(r.qty, r.s_warehouse) for r in entry.items if r.item_code == "T-Feed"], [(10, self.brooder)]
		)
		(transfer,) = frappe.get_all(
			"Stock Entry",
			filters={"project": CODE, "purpose": "Material Transfer", "docstatus": 1},
			pluck="name",
		)
		transfer = frappe.get_doc("Stock Entry", transfer)
		self.assertEqual(
			[(r.item_code, r.qty, r.s_warehouse, r.t_warehouse, r.project) for r in transfer.items],
			[("T-Feed", 5, self.brooder, grow, CODE)],
		)
		self.assertEqual(self._feed_in(self.brooder), 0)
		self.assertEqual(self._feed_in(grow), 5)

	def test_stage_manufacture_entry_cannot_be_cancelled(self):
		receive_chicks(500, "2026-12-01")
		entry = frappe.get_doc("Stock Entry", self._confirm("2026-12-29"))
		with self.assertRaisesRegex(frappe.ValidationError, "Stage moves can't be undone by cancelling"):
			entry.cancel()
		self.assertEqual(frappe.db.get_value("Stock Entry", entry.name, "docstatus"), 1)

	def test_confirm_with_stage_index_outside_template_is_refused(self):
		receive_chicks(500, "2026-12-01")
		frappe.db.set_value("Project", CODE, "livestock_stage_idx", 9)
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._confirm("2026-12-29")
		self.assertIn("does not have", str(ctx.exception))

	def test_future_posting_date_is_refused(self):
		receive_chicks(500, "2026-12-01")
		with freeze_time("2026-12-29 12:00:00"):
			with self.assertRaisesRegex(frappe.ValidationError, "future date"):
				stage_change.confirm(CODE, "2026-12-30")
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 0)
		self.assertFalse(frappe.db.exists("Stock Entry", {"work_order": self._wo("T-Broiler Grower")}))

	def test_confirm_with_no_survivors_is_refused_and_rolls_back(self):
		receive_chicks(500, "2026-12-01")
		self._log_deaths(1, 500, "2026-12-03")
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._confirm("2026-12-29")
		self.assertIn("No birds are alive", str(ctx.exception))
		self.assertEqual(frappe.db.get_value("Project", CODE, "livestock_stage_idx"), 0)
		self.assertFalse(
			frappe.db.exists("Stock Entry", {"work_order": self._wo("T-Broiler Grower"), "docstatus": 1})
		)
		self.assertEqual(frappe.db.get_value("Work Order", self._wo("T-Broiler"), "docstatus"), 0)
