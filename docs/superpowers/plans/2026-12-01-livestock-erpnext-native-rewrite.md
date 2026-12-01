# Livestock ERPNext-native Rewrite — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the custom-primitive `frappe_livestock` app with a thin orchestration layer that runs each livestock batch through ERPNext's own Purchase, Project, Batch, Production Plan, BOM, Work Order, Job Card, Stock Entry and POS documents.

**Architecture:** A few config doctypes (Livestock Template, Livestock House Role, Livestock Settings) and custom fields on standard doctypes. Domain services live in `frappe_livestock/livestock/*.py`, one file per responsibility, and are wired through `doc_events` and a daily scheduler. Thin whitelisted wrappers live in `frappe_livestock/api/`. UI is native first (Workspace, Number Cards, Project form section); there are only two custom dialogs and one small page.

**Tech Stack:** Frappe / ERPNext v16, Python 3.14, `frappe.tests.IntegrationTestCase`, desk JS (`frappe.ui.Dialog`, `frappe.render_template`), one SCSS/CSS file using Frappe CSS variables.

**Spec:** `docs/superpowers/specs/2026-12-01-livestock-erpnext-native-design.md` (read it before any task; section refs below are to it).

## Global Constraints

- Frappe/ERPNext v16 app layout. Whitelisted methods live under `frappe_livestock/api/…` and are called as `frappe_livestock.api.<module>.<fn>`.
- ERPNext stays the ledger. Write only standard ERPNext documents, plus the config doctypes and custom fields listed in Task 1. No parallel stock or cost bookkeeping.
- Low volume. Synchronous code only: no `enqueue`, no queues, no retry machinery.
- Species-generic. Stage items, weeks, checklists, house roles and prefixes are template data. No `"Broiler"` literal outside tests and fixtures.
- Loss on a batch is **only** logged mortality. No code path may book process loss from anything other than a Mortality Log row.
- The app never books a physical event (stage move) without the owner's confirm call. Scheduler jobs may only close week cards, notify and complete sold-out batches.
- No timers. Time logs are written by the app, covering a whole week.
- UI (§7.8): native first. Custom views use `frappe.ui.Dialog` / `frappe.render_template` with `.html` templates and **no string-concatenated HTML**. One stylesheet built on Frappe CSS variables. Capture views must work at 360px wide.
- Tests run on a dedicated site: `cd /home/gift/Documents/code-projects/frappe/v16 && bench --site livestock_test.localhost run-tests --app frappe_livestock [--module <dotted.module>]`.
- Ruff (line-length 110, tabs) and prettier via pre-commit. Run `pre-commit run --files <changed>` before each commit.

## Review Focus

1. **Two batches placed on the same day** (same template): the batch code must not collide. Expect `BRL-2026-12-01` and then `BRL-2026-12-01-2`. Owner: Task 4.
2. **No free slot in the required house role** when chicks are received, or at stage confirm: expect a clear `frappe.ValidationError` naming the house role, and nothing half-created (no orphan Project/Batch). Owner: Task 3 (helper) and Task 4.
3. **Mortality exceeding the birds alive** (typo "300" instead of "3"): expect rejection, not negative stock or a negative completed qty. Owner: Task 5.
4. **Cancelling a chick Purchase Receipt after the batch was born**: expect the cancel to be blocked while any Work Order of the batch has stock entries. Before then, it cascades (cancel WO, Production Plan; Project → Cancelled; slot freed). Owner: Task 4.
5. **Feed bought for a batch that has since moved slots, or is now Selling**: the receipt must land in the batch's *current* slot (or the selling warehouse) at posting time, never a stale one. Owner: Task 6.

---

## File Structure

```
frappe_livestock/
  hooks.py                         # rewritten: doc_events, scheduler, fixtures, doctype_js, app_include_css
  install.py                       # after_install/after_migrate: settings defaults, disable capacity planning
  fixtures/custom_field.json       # all custom fields (Task 1)
  frappe_livestock/doctype/
    livestock_settings/            # single
    livestock_house_role/          # name only
    livestock_template/            # + controller calls template.sync_template
    livestock_template_stage/      # child
    livestock_template_week_task/  # child
    livestock_input_group/         # child (Table MultiSelect: item_group)
    livestock_week_task_row/       # child on Job Card
    livestock_mortality_log/       # child on Job Card
  livestock/
    __init__.py
    naming.py        # batch codes, stage batch ids
    template.py      # Operations + BOMs from template
    housing.py       # slots, workstations, occupancy
    birth.py         # chick receipt → Project/Batch/PP/WOs
    week_cards.py    # job card tasks, mortality, auto-close
    purchases.py     # feed/medicine rows → project + current slot
    stage_change.py  # due list + confirm
    selling.py       # sales stamp, selling mortality/feed, sell-out
    metrics.py       # alive, deaths, cost to date, revenue, profit
    reminders.py     # overdue notifications
    scheduler.py     # daily()
  api/
    batch.py         # whitelisted: confirm_stage_change, log_mortality, batch_overview, housing_overview, active_batches
  public/
    js/project_livestock.js, js/job_card_livestock.js, js/purchase_livestock.js, js/housing.js
    css/livestock.css
  templates/livestock/batch_overview.html, housing_overview.html
  frappe_livestock/page/livestock_housing/
  frappe_livestock/workspace/livestock/livestock.json (+ number_card/, dashboard_chart/)
  tests/
    factories.py     # shared fixtures: items, template, houses, supplier, receive_chicks()
    test_template.py, test_housing.py, test_birth.py, test_week_cards.py, test_purchases.py,
    test_stage_change.py, test_selling.py, test_metrics.py, test_scheduler.py, test_lifecycle.py
```

---

### Task 0: Clean slate and test site

**Files:**
- Delete: everything under `frappe_livestock/frappe_livestock/doctype/`, `frappe_livestock/frappe_livestock/page/`, `frappe_livestock/api/*` (except `__init__.py`), `frappe_livestock/public/js/*`, `frappe_livestock/patches/*.py` (keep `__init__.py`), `frappe_livestock/tasks.py`, `frappe_livestock/installer.py`, `frappe_livestock/tests/test_tasks.py`, old workspace JSON.
- Modify: `frappe_livestock/hooks.py` (strip to app metadata + `required_apps = ["erpnext"]`), `frappe_livestock/patches.txt` (empty sections).

- [ ] **Step 1:** Work on a new branch `rewrite/erpnext-native`, created from `version-16`.
- [ ] **Step 2:** Delete the files above. `git grep -n "Livestock Batch\|Feed Event\|Batch Cost\|Livestock Type"` must return nothing outside `docs/`.
- [ ] **Step 3:** Create the test site:
  `bench new-site livestock_test.localhost --admin-password admin --install-app erpnext --install-app frappe_livestock`, then `bench --site livestock_test.localhost set-config allow_tests true`. Run ERPNext setup-wizard defaults via `bench --site livestock_test.localhost execute erpnext.setup.utils.before_tests`.
- [ ] **Step 4:** `bench --site livestock_test.localhost migrate` succeeds with no errors.
- [ ] **Step 5:** Commit: `chore: remove custom-primitive implementation`.

---

### Task 1: Config doctypes, custom fields, install defaults

**Files:**
- Create: the 8 doctypes listed in File Structure, `fixtures/custom_field.json`, `install.py`
- Modify: `hooks.py` (`fixtures`, `after_install`, `after_migrate`)
- Test: `tests/test_install.py`, `tests/factories.py`

**Doctype fields (exact):**
- **Livestock House Role** (autoname `field:role_name`): `role_name` Data reqd unique.
- **Livestock Template** (autoname `field:template_name`): `template_name` Data reqd; `batch_prefix` Data reqd (e.g. `BRL`); `stocking_item` Link Item reqd; `selling_warehouse` Link Warehouse reqd; `input_item_groups` Table MultiSelect → Livestock Input Group (`item_group` Link Item Group); `stages` Table → Livestock Template Stage; `week_tasks` Table → Livestock Template Week Task.
- **Livestock Template Stage:** `stage_item` Link Item reqd, `from_item` Link Item reqd, `start_week` Int reqd, `end_week` Int reqd, `house_role` Link Livestock House Role reqd, `bom` Link BOM read-only.
- **Livestock Template Week Task:** `week` Int reqd, `task` Data reqd.
- **Livestock Week Task Row** (child on Job Card): `task` Data, `done` Check, `note` Small Text.
- **Livestock Mortality Log** (child on Job Card): `date` Date reqd default Today, `qty` Int reqd, `reason` Small Text.
- **Livestock Settings** (single): `company` Link Company reqd, `default_template` Link Livestock Template, `stage_reminder_days` Int default 3.

**Custom fields (fixture, exact fieldnames):**
- Warehouse: `livestock_house_role` (Link Livestock House Role), `livestock_occupied_by` (Link Project, read_only), `livestock_last_emptied_on` (Date, read_only).
- Project: `livestock_template` (Link Livestock Template, read_only), `livestock_placement_date` (Date, ro), `livestock_placed_qty` (Int, ro), `livestock_status` (Select `\nGrowing\nSelling\nCompleted\nCancelled`, ro), `livestock_stage_idx` (Int, ro; 0-based index into template stages; equals `len(stages)` once Selling), `livestock_slot` (Link Warehouse, ro), `livestock_production_plan` (Link Production Plan, ro).
- Batch: `livestock_project` (Link Project, ro).
- Job Card: `livestock_week` (Int, ro), `livestock_week_tasks` (Table Livestock Week Task Row), `livestock_mortality` (Table Livestock Mortality Log).

**Interfaces:**
- Produces: `frappe_livestock.install.after_install()`, `after_migrate()`; `tests/factories.py`: `make_broiler_setup() -> dict` returning `{"template": str, "company": str, "supplier": str, "brooder_slots": [str, str], "grow_slots": [str, str], "selling_warehouse": str, "feed_item": str, "medicine_item": str}`. It is idempotent and builds: items `T-Day-Old Chick`, `T-Broiler Grower`, `T-Broiler` (stock, `has_batch_no=1`), `T-Feed`, `T-Medicine` (stock, item groups `T-Feed Group`/`T-Medicine Group`); house roles `T-Brooder`, `T-Grow House`; group warehouses `T-Brooder House`, `T-Grow House` with child slots `Side A`/`Side B`; template `T-Broiler` (`batch_prefix "T-BRL"`, `selling_warehouse "T-Shop"`) with stages DOC→Grower weeks 1–4 (`T-Brooder`) and Grower→Broiler weeks 5–7 (`T-Grow House`), week tasks `{week:2, task:"Vaccinate Gumboro"}`, `{week:1, task:"Check brooder temp"}`.

- [ ] **Step 1: Failing test** `tests/test_install.py::test_after_install_sets_manufacturing_defaults`: after `after_install()`, `frappe.db.get_single_value("Manufacturing Settings", "disable_capacity_planning") == 1`, and `frappe.get_meta("Job Card").has_field("livestock_mortality")` is true.
- [ ] **Step 2:** Run `--module frappe_livestock.tests.test_install` → FAIL.
- [ ] **Step 3:** Create the doctypes (via JSON files in the module), the fixture, `install.py` (sets `disable_capacity_planning=1`; ensures `Livestock Settings.company` = default company if empty). Hook `after_install`/`after_migrate`. `fixtures = [{"dt": "Custom Field", "filters": [["fieldname", "like", "livestock_%"]]}]`.
- [ ] **Step 4:** `bench --site livestock_test.localhost migrate`, then run the test → PASS.
- [ ] **Step 5:** Write `tests/factories.py::make_broiler_setup`. It depends on Task 2's sync, so its own test lives in Task 2.
- [ ] **Step 6:** Commit: `feat: livestock config doctypes and custom fields`.

---

### Task 2: Template → Operations + BOMs

**Files:**
- Create: `livestock/template.py`, controller `livestock_template.py` (`validate` → `validate_stages`, `on_update` → `sync_template`)
- Test: `tests/test_template.py`

**Interfaces:**
- Produces:
  - `week_operation_name(template: str, week: int) -> str`, returns `f"{template} W{week:02d}"`.
  - `ensure_week_operations(template_doc) -> None`, creating one Operation per week with description = that week's tasks joined by newlines.
  - `sync_template(template_doc) -> None`, which for each stage ensures an active default submitted BOM: item = `stage_item`, one raw row (`from_item`, qty 1), `with_operations=1`, operations = the stage's weeks in order, each with `sequence_id = week`, `time_in_mins=1`, `workstation` empty, `hour_rate=0`, and `process_loss_percentage=0`. It writes the BOM name to `stage.bom`. If an existing default BOM's rows/operations differ, it makes a new BOM default and deactivates the old one. If nothing changed, it creates no new BOM.
  - `get_stage(template: str, idx: int) -> frappe._dict` (stage row).
- `validate_stages`: stages are contiguous (`stage[i].start_week == stage[i-1].end_week + 1`), the first `from_item == stocking_item`, and `stage[i].from_item == stage[i-1].stage_item`. Each stage item has `has_batch_no=1`.

- [ ] **Step 1: Failing tests:**
  - `test_sync_creates_week_operations`: after `make_broiler_setup()`, Operations `T-Broiler W01`…`T-Broiler W07` exist, and `W02`'s description contains `Vaccinate Gumboro`.
  - `test_sync_creates_stage_boms`: the stage 0 BOM has item `T-Broiler Grower`, one item row `T-Day-Old Chick` qty 1, operations `W01..W04` with sequence_ids `[1,2,3,4]`, `process_loss_percentage == 0`, docstatus 1, `is_default == 1`.
  - `test_resave_unchanged_template_keeps_bom`: saving again leaves the same `stage.bom`.
  - `test_gap_between_stages_rejected`: setting stage 1 `start_week=6` raises `frappe.ValidationError`.
- [ ] **Step 2:** Run `--module frappe_livestock.tests.test_template` → FAIL.
- [ ] **Step 3:** Implement as per Interfaces.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `feat: generate week operations and stage BOMs from template`.

---

### Task 3: Housing: slots, workstations, occupancy

**Files:**
- Create: `livestock/housing.py`
- Modify: `hooks.py` (`Warehouse.on_update` → `housing.ensure_slot_workstation`)
- Test: `tests/test_housing.py`

**Interfaces:**
- Produces:
  - `slots_for_role(role: str, company: str) -> list[str]`: leaf warehouses whose parent group has `livestock_house_role = role`.
  - `pick_free_slot(role: str, company: str) -> str`: a free slot (`livestock_occupied_by` empty) with the oldest `livestock_last_emptied_on` (never-used sorts first). If none is free, it raises `frappe.ValidationError` with the message `No free slot in house role {role}`.
  - `occupy(slot: str, project: str) -> None` / `release(slot: str, on_date: str) -> None` (sets `livestock_occupied_by` empty and `livestock_last_emptied_on = on_date`). Both use `db_set`.
  - `ensure_slot_workstation(warehouse_doc, method=None) -> None`: for leaf warehouses under a house-role group, it ensures a Workstation named the same as the warehouse, with `warehouse` set, `hour_rate 0` and `production_capacity 1`.
  - `housing_rows(company: str) -> list[dict]`: `{house, role, slot, occupied_by, batch_status, last_emptied_on, rested_days}`.

- [ ] **Step 1: Failing tests:**
  - `test_pick_prefers_longest_rested`: Side A emptied 2026-11-01 and Side B emptied 2026-11-20 → picks Side A.
  - `test_pick_skips_occupied`: occupying Side A → picks Side B.
  - `test_no_free_slot_raises`: occupying both → `frappe.ValidationError` whose message contains the role (Review Focus 2).
  - `test_slot_gets_workstation`: after setup, each of the 4 slots has a Workstation with the same name and `warehouse` equal to the slot.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `feat: configurable housing slots with occupancy and workstations`.

---

### Task 4: Chick receipt → batch is born

**Files:**
- Create: `livestock/naming.py`, `livestock/birth.py`
- Modify: `hooks.py` (`Purchase Receipt`: `validate` → `birth.prepare_receipt`, `on_submit` → `birth.on_receipt_submit`, `before_cancel` → `birth.before_receipt_cancel`, `on_cancel` → `birth.on_receipt_cancel`)
- Test: `tests/test_birth.py`; add `receive_chicks(qty: int, posting_date: str, rate: float = 1.0) -> str` (returns the submitted PR name) to `tests/factories.py`

**Interfaces:**
- Consumes: `housing.pick_free_slot/occupy/release`, `template.get_stage`, the custom fields from Task 1.
- Produces:
  - `naming.batch_code(prefix: str, placement_date: str) -> str`: `f"{prefix}-{YYYY-MM-DD}"`, with a `-2`, `-3`… suffix while a Project with that name exists.
  - `naming.stage_batch_id(code: str, item_code: str, template: str) -> str`: `f"{code}-DOC"` for the stocking item, otherwise `f"{code}-S{idx+1}"` for stage `idx`'s item. *(Generic: no species words.)*
  - `naming.ensure_batch(batch_id: str, item_code: str, project: str) -> str`: creates the Batch if missing, with `livestock_project` set.
  - `birth.template_for_stocking_item(item_code: str) -> str | None`.
  - `birth.prepare_receipt(doc, method=None)`: for rows whose item is a template's stocking item and that have no `project` yet, it reserves the code, creates Project (`insert(set_name=code)`, `project_name=code`, livestock fields with `livestock_status="Growing"` and `livestock_stage_idx=0`), creates the `-DOC` batch, picks a slot for stage 0's house role, and sets the row's `project`, `warehouse = slot`, `use_serial_batch_fields=1` and `batch_no`. A receipt carries at most one stocking row (more raises ValidationError).
  - `birth.on_receipt_submit(doc, method=None)`: `occupy(slot, project)`; creates a Production Plan (company, project, `po_items` = final stage item, qty = placed, with sub-assembly items fetched so each stage gets a Work Order) and calls `make_work_order()`. Then, for each Work Order: `project`, `source_warehouse = wip_warehouse = slot` of its stage (later stages are filled at confirm), `fg_warehouse` = next stage's slot (or the template's `selling_warehouse` for the final stage; filled at confirm), `skip_transfer=1` and `planned_start_date` = placement + (start_week − 1) × 7 days. Stage 0's Work Order is submitted, which creates its Job Cards. The others stay Draft. It stores `livestock_production_plan`.
  - `birth.before_receipt_cancel(doc, method=None)`: raises ValidationError if any Work Order of the project has a submitted Stock Entry. `on_receipt_cancel` cancels/deletes the WOs and PP, sets Project `livestock_status="Cancelled"` and `status="Cancelled"`, and releases the slot.
- Note: verify with the ERPNext source that `make_work_order` creates sub-assembly WOs for each stage when `sub_assembly_items` is populated (`production_plan.py:925-1000`). If PP sub-assembly creation doesn't fit, create one Work Order per stage directly with `production_plan` set, and keep the PP as the batch's plan record.

- [ ] **Step 1: Failing tests:**
  - `test_receipt_creates_project_and_batch`: `receive_chicks(500, "2026-12-01")` → Project `T-BRL-2026-12-01` (factory prefix `T-BRL`), with `livestock_placed_qty 500`, `livestock_status "Growing"` and `livestock_stage_idx 0`. Batch `T-BRL-2026-12-01-DOC` has `livestock_project` equal to the project. The PR row's `project` and `batch_no` are set, and its warehouse is a brooder slot whose `livestock_occupied_by` is the project.
  - `test_receipt_creates_stage_work_orders`: two Work Orders with that project. Stage 0's WO is submitted, with item `T-Broiler Grower`, qty 500 and 4 Job Cards. Stage 1's WO is Draft.
  - `test_same_day_batches_get_suffix` (Review Focus 1): a second `receive_chicks(300, "2026-12-01")` → `T-BRL-2026-12-01-2` in the other brooder slot.
  - `test_third_batch_without_slot_fails_cleanly` (Review Focus 2): a third receipt raises ValidationError, and no Project `T-BRL-2026-12-01-3` or batch exists afterwards (`frappe.db.rollback` behaviour: assert via `frappe.db.exists`).
  - `test_cancel_receipt_before_any_stage_entry_cascades` and `test_cancel_receipt_after_stage_entry_blocked` (Review Focus 4).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `feat: chick receipt creates project, batch, production plan and work orders`.

---

### Task 5: Week cards: checklist, mortality, auto-close

**Files:**
- Create: `livestock/week_cards.py`
- Modify: `hooks.py` (`Job Card`: `before_insert` → `week_cards.populate_card`, `validate` → `week_cards.validate_mortality`)
- Test: `tests/test_week_cards.py`

**Interfaces:**
- Produces:
  - `week_bounds(project: str, week: int) -> tuple[datetime, datetime]`: from placement + (week−1)×7 days at 00:00:00, to +7 days minus 1 second.
  - `populate_card(doc, method=None)`: if the WO has a livestock project, it sets `livestock_week` from the operation name suffix (`W03` → 3) and copies the template week tasks into `livestock_week_tasks`.
  - `deaths_in_card(card) -> int`: the sum of `livestock_mortality.qty`.
  - `validate_mortality(doc, method=None)`: deaths ≤ the card's `for_quantity`, otherwise ValidationError `Mortality ({n}) exceeds birds alive ({m})` (Review Focus 3). Qty must be > 0.
  - `close_card(card_name: str, on: datetime | None = None) -> None`: appends one time log with `from_time, to_time` = `week_bounds` (to_time capped at `on`), `completed_qty = for_quantity − deaths`, `process_loss_qty = deaths`, sets the card's `process_loss_qty = deaths`, and submits. Idempotent if already submitted.
  - `close_elapsed_cards(today: str) -> list[str]`: closes every open livestock card whose week has ended before `today`.
- Rule: weeks are operations with sequential `sequence_id`. ERPNext sums per-operation loss (`work_order.py:3808 get_upstream_process_loss`), so each card carries **only that week's deaths**, and the next card's `for_quantity` is the previous card's completed qty. Verify `for_quantity` propagation on the actual v16 source. If cards all carry the WO qty instead, set `completed_qty = for_quantity − cumulative deaths to date` and `process_loss_qty = cumulative deaths`. The tests below are the contract either way.

- [ ] **Step 1: Failing tests** (batch from `receive_chicks(500,"2026-12-01")`):
  - `test_card_gets_week_and_tasks`: week 2's card has `livestock_week == 2` and a task row `Vaccinate Gumboro` with `done == 0`.
  - `test_close_card_books_week_deaths`: log 3 deaths on week 1, then `close_card` → docstatus 1, `total_completed_qty == 497`, `process_loss_qty == 3`, and one time log spanning 2026-12-01 00:00:00 → 2026-12-07 23:59:59.
  - `test_unticked_tasks_do_not_block_close`: week 2 with no tasks ticked still submits.
  - `test_mortality_over_alive_rejected` (Review Focus 3).
  - `test_concurrent_batches_cards_close`: two batches in different slots both close week 1 with no overlap error.
  - `test_close_elapsed_cards_only_past_weeks`: on `2026-12-09`, only week 1 closes.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `feat: weekly job cards with checklist, mortality and auto-close`.

---

### Task 6: Feed / medicine purchases land on the chosen batch

**Files:**
- Create: `livestock/purchases.py`, `public/js/purchase_livestock.js`
- Modify: `hooks.py` (`validate` on Purchase Order, Purchase Receipt, Purchase Invoice → `purchases.route_input_rows`; `doctype_js` for the three)
- Test: `tests/test_purchases.py`

**Interfaces:**
- Produces:
  - `active_batches(company: str) -> list[dict]`: `{project, label}` for projects with `livestock_status in ("Growing","Selling")`, label `"{project} · wk{n} · {slot or selling warehouse}"`.
  - `current_location(project: str) -> str`: `livestock_slot` while Growing, the template's `selling_warehouse` while Selling.
  - `is_input_item(item_code: str, template: str) -> bool`.
  - `route_input_rows(doc, method=None)`: for input-item rows with a livestock `project`, it sets `warehouse` (PR/PI with `update_stock`) to `current_location(project)` at validate time (Review Focus 5). If exactly one batch is active and the row has no project, it prefills that project. If several are active and the row has none, it leaves the row alone (an ordinary purchase).
- JS: on input-item rows, the `project` field query is limited to `frappe_livestock.api.batch.active_batches`, with the label shown via the link title. That's all the picker UI there is: the standard `project` column.

- [ ] **Step 1: Failing tests:**
  - `test_single_active_batch_prefilled`: one batch; a PR for `T-Feed` × 10 with no project → row project = batch, warehouse = its brooder slot.
  - `test_chosen_batch_respected_with_two_active`: two batches; row project = the second → warehouse = the second's slot.
  - `test_no_prefill_when_ambiguous`: two batches, no project → project stays empty.
  - `test_feed_for_selling_batch_goes_to_selling_warehouse` (Review Focus 5): set the project to Selling → warehouse = `selling_warehouse`.
  - `test_non_input_item_untouched`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `feat: route feed and medicine purchases to the chosen batch`.

---

### Task 7: Stage change: due list and one-tap confirm

**Files:**
- Create: `livestock/stage_change.py`, `api/batch.py` (`confirm_stage_change`)
- Test: `tests/test_stage_change.py`

**Interfaces:**
- Consumes: `week_cards.close_card`, `housing.pick_free_slot/occupy/release`, `naming.stage_batch_id/ensure_batch`, `template.get_stage`.
- Produces:
  - `due_batches(today: str) -> list[dict]`: Growing projects where `today ≥ placement + (end_week of current stage)×7 − 1`, as `{project, stage_idx, from_item, to_item, expected_date, next_role, suggested_slot}`. `suggested_slot` is None for the final stage.
  - `confirm(project: str, posting_date: str, slot: str | None = None) -> str` (returns the Manufacture Stock Entry name). In one transaction:
    1. Close all open cards of the current WO with `on = posting_date` end-of-day.
    2. Build the Manufacture entry via `erpnext.manufacturing.doctype.work_order.work_order.make_stock_entry(wo, "Manufacture", qty=placed_or_alive)`. Set the consumed row's batch to the current stage batch. Set the FG row's batch to `ensure_batch(stage_batch_id(...))` and its `t_warehouse` to the new slot (or `selling_warehouse`). Append one consumed row per input item with stock in the current location for this project, using its full qty, `s_warehouse` = current location, and its batch if the item is batched. Assert the entry's `process_loss_qty` equals the sum of logged deaths for the stage (ERPNext sets it from cards); if it doesn't, raise.
    3. Submit. Release the old slot (`on_date=posting_date`). Occupy the new one. Set `livestock_stage_idx += 1` and `livestock_slot`.
    4. If there's a next stage, set its WO's `source/wip_warehouse` = new slot and `fg_warehouse` = next-next slot/selling, then submit it. Otherwise set `livestock_status = "Selling"` and `livestock_slot = None`. *(During Selling the birds are in `selling_warehouse`. The physical grow-house slot stays occupied: keep `livestock_occupied_by` and only release it in Task 8's sell-out.)* So for the final stage, step 3 doesn't release the slot.
  - `api.batch.confirm_stage_change(project, posting_date, slot=None)`: whitelisted, needs the `Manufacturing User` or `Stock Manager` role, and calls `confirm`.

- [ ] **Step 1: Failing tests** (500 chicks; 3 deaths week 1, 2 deaths week 3):
  - `test_not_due_before_last_week`: `due_batches("2026-12-20") == []`; `due_batches("2026-12-28")` lists the batch with `suggested_slot` in the grow house.
  - `test_confirm_converts_with_loss_equal_to_deaths`: `confirm(project, "2026-12-29")` → entry submitted, FG `T-Broiler Grower` qty 495 with batch `{code}-S1` in a grow slot, `process_loss_qty == 5`. The brooder slot is released with `last_emptied_on == 2026-12-29`. Stage 1's WO is submitted.
  - `test_confirm_with_zero_deaths_has_zero_loss`: no deaths → `process_loss_qty == 0` and FG qty 500 (the owner's original pain).
  - `test_feed_consumed_into_valuation`: buy 10 `T-Feed` @ 20 for the batch before confirm → the entry consumes 10 `T-Feed`, the Grower batch valuation includes chicks + 200, and the slot has 0 `T-Feed` left.
  - `test_final_confirm_sets_selling`: confirm both stages → `livestock_status == "Selling"`, `T-Broiler` stock in `selling_warehouse` with batch `{code}-S2`, and the grow slot is still occupied.
  - `test_confirm_without_free_slot_rolls_back` (Review Focus 2): fill both grow slots → ValidationError, and the stage 0 WO has no Manufacture entry.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `feat: one-tap stage change with exact mortality loss and feed consumption`.

---

### Task 8: Selling phase: sales stamp, selling mortality/feed, sell-out

**Files:**
- Create: `livestock/selling.py`
- Modify: `hooks.py` (`validate` on `POS Invoice`, `Sales Invoice` → `selling.stamp_project`; `on_submit` on both → `selling.check_sell_out`)
- Test: `tests/test_selling.py`

**Interfaces:**
- Produces:
  - `stamp_project(doc, method=None)`: for each item row whose `batch_no` (or its serial-and-batch bundle's batches) is a livestock batch, it sets `row.project = batch.livestock_project`. Runs in **validate**, before the stock ledger is written. If one row draws from two batches (bundle), use the batch with the largest qty in the bundle; don't split the row (documented simplification).
  - `log_selling_mortality(project: str, qty: int, posting_date: str, reason: str | None) -> str`: a Material Issue Stock Entry of the final item from `selling_warehouse`, with the final stage batch and `project` set, and remarks = reason. Raises if qty > batch qty.
  - `check_sell_out(doc, method=None)`: for each livestock project touched, if the final-stage batch qty is 0, it calls `sell_out(project, doc.posting_date)`.
  - `sell_out(project: str, on_date: str) -> None`: issues every input-item stock still in `selling_warehouse` for this project (Material Issue, project set). This is the Selling-phase feed write-off (owner decision 13). It then sets `livestock_status="Completed"` and Project `status="Completed"`, and releases the grow slot.
- Note: input stock in `selling_warehouse` is per-project only via the purchase row's project. Track it as: the qty received there by Purchase Receipts with that project, minus the qty already issued for it (stock ledger entries with `project`). Function: `selling_input_balance(project) -> list[dict(item_code, qty)]`.

- [ ] **Step 1: Failing tests** (a batch taken to Selling with 495 birds):
  - `test_pos_invoice_row_gets_project`: a POS/Sales Invoice (`update_stock=1`) of 10 `T-Broiler` with batch `{code}-S2` → the row's project is the batch project, and the Stock Ledger Entry for it has `project` set.
  - `test_selling_mortality_material_issue`: `log_selling_mortality(project, 2, ...)` → submitted Material Issue, and batch qty drops by 2.
  - `test_feed_bought_while_selling_written_off_at_sell_out`: buy 5 `T-Feed` for the project while Selling, then sell the remaining birds → Material Issue of 5 `T-Feed` with the project. Project `Completed`, grow slot released.
  - `test_two_batches_selling_fifo_attribution`: two Selling batches; selling with explicit batch picks gives each row its own project.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `feat: selling phase attribution, mortality and sell-out`.

---

### Task 9: Batch metrics

**Files:**
- Create: `livestock/metrics.py`
- Test: `tests/test_metrics.py`

**Interfaces:**
- Produces `batch_metrics(project: str, as_of: str | None = None) -> dict` with keys:
  `code, template, status, placement_date, age_days, week, stage_label, location, placed, deaths, alive, sold, cost_to_date, cost_per_bird, est_mortality_loss, revenue, profit`.
  - `deaths` = Job Card mortality rows + selling Material Issues of the final item for the project.
  - `alive` = placed − deaths − sold.
  - `cost_to_date` = Σ base net amount of submitted Purchase Invoice rows and of Purchase Receipt rows not yet invoiced, with `project` = this project. Stock purchases are invisible to ERPNext project costing (spec §12).
  - `cost_per_bird` = cost_to_date / alive (0 when alive is 0); `est_mortality_loss` = deaths × cost_to_date / placed.
  - `revenue` = Σ base net amount of submitted Sales/POS Invoice rows with this project (POS invoices that are consolidated aren't double-counted: count Sales Invoice rows plus unconsolidated POS rows).
  - `profit` = revenue − cost_to_date.

- [ ] **Step 1: Failing test** `test_metrics_full_cycle_numbers`: 500 chicks @ 1.00, feed 10 @ 20, 5 deaths, 100 sold @ 5.00 →
  `cost_to_date == 700`, `deaths == 5`, `alive == 395`, `revenue == 500`, `profit == -200`, `cost_per_bird == round(700/395, 2)`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `feat: batch metrics`.

---

### Task 10: Daily scheduler and reminders

**Files:**
- Create: `livestock/reminders.py`, `livestock/scheduler.py`
- Modify: `hooks.py` (`scheduler_events = {"daily": ["frappe_livestock.livestock.scheduler.daily"]}`)
- Test: `tests/test_scheduler.py`

**Interfaces:**
- Produces `scheduler.daily(today: str | None = None) -> None`, which calls `week_cards.close_elapsed_cards(today)`, then `reminders.notify_due(today)`.
- `reminders.notify_due(today) -> list[str]`: for `stage_change.due_batches(today)`, it creates a Notification Log for users with `Manufacturing User`, subject `"{project}: move to {next_role or 'selling'}?"`, linked to the Project. It creates one per batch per day (dedupe on subject + date). Once `today ≥ expected_date + stage_reminder_days`, the subject is prefixed with `Overdue: `.
- It must never call `stage_change.confirm` (Global Constraint).

- [ ] **Step 1: Failing tests:** `test_daily_closes_cards_and_notifies_once` (run `daily("2026-12-28")` twice → one notification, week 1–3 cards submitted); `test_overdue_prefix`; `test_daily_never_converts` (no Manufacture entry exists after `daily` well past due).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `feat: daily scheduler closes week cards and nudges stage changes`.

---

### Task 11: UI: workspace, batch overview, dialogs, housing view

**Files:**
- Create: `api/batch.py` (add `batch_overview(project)`, `housing_overview()`, `log_mortality(project, qty, reason=None, posting_date=None)`, `active_batches()`), `public/js/project_livestock.js`, `public/js/job_card_livestock.js`, `public/js/housing.js` + page `livestock_housing`, `templates/livestock/batch_overview.html`, `templates/livestock/housing_overview.html`, `public/css/livestock.css`, workspace `Livestock` with Number Cards (Active batches, Birds alive, Stage changes due) and a Dashboard Chart (deaths per week).
- Modify: `hooks.py` (`doctype_js` for Project and Job Card, `app_include_css`)
- Test: `tests/test_api.py`

**Interfaces:**
- `log_mortality(project, qty, reason=None, posting_date=None) -> dict`: while Growing it appends to the open week card for `posting_date` (creating nothing new). While Selling it calls `selling.log_selling_mortality`. Returns `batch_metrics`.
- `batch_overview(project) -> dict`: `batch_metrics` + `weeks: [{week, card, status, tasks_done, tasks_total, deaths, attachments: [file_url]}]`.
- Role gate: all four methods require `Manufacturing User`, `Stock User` or `System Manager`. Otherwise `frappe.PermissionError`.

**UI behaviour:**
- **Project form** (livestock projects only): a dashboard section rendered from `batch_overview.html`. It shows a header strip (code, week n, stage, location), a stat row (Alive, Deaths, Cost/bird, Profit), and a week timeline (one row per week: ticked/total, deaths, photo thumbnails linking to the card). Buttons: **Log mortality** (primary) and **Move to {next role}** (shown only when due).
- **Log mortality dialog:** `frappe.ui.Dialog` with Qty (Int, big), Reason (Small Text) and Date (default today). One screen, submit = primary action.
- **Confirm stage dialog:** shows from → to item, birds alive, deaths this stage (= the loss that will be booked) and feed to be consumed. Date and slot (prefilled) are editable. Primary: **Confirm move**.
- **Job Card form:** for livestock cards, it hides time-log/timer UI (`frm.toggle_display` on time_logs and the start/pause buttons), shows the week tasks table and the mortality table first, and keeps standard attachments.
- **Housing page:** a grid of houses → slots (occupied by, status, rested days), from `housing_overview.html`.
- CSS only through `var(--…)` Frappe tokens. Every class is prefixed `lv-`. Nothing is wider than the viewport at 360px.

- [ ] **Step 1: Failing tests** (`tests/test_api.py`): `test_log_mortality_growing_hits_open_card`, `test_log_mortality_selling_issues_stock`, `test_api_requires_role` (Guest/`Website User` → PermissionError), `test_batch_overview_has_weeks` (7 week entries after full placement).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement the API and then the UI. **Step 4:** Run → PASS.
- [ ] **Step 5: Visual check:** `bench build --app frappe_livestock`. Start `bench start` against `livestock_test.localhost` with demo data from `tests/factories.py` (a `bench execute` helper `frappe_livestock.tests.factories.demo_batch`). Screenshot (using the run skill or browser tools) the Project form, both dialogs and the Housing page at 1280px and 360px, in light and dark. No horizontal scroll, no unstyled default HTML, no overlapping text. Fix anything that fails and retake the shots.
- [ ] **Step 6:** Commit: `feat: livestock workspace, batch overview, capture dialogs, housing view`.

---

### Task 12: End-to-end lifecycle test and README

**Files:**
- Create: `tests/test_lifecycle.py`
- Modify: `README.md` (setup: create house roles, houses/slots, items, template, settings; daily use: buy chicks, buy feed with batch picker, tick weeks, log mortality, confirm moves, sell)

- [ ] **Step 1: Test** `test_full_broiler_batch`: setup → receive 500 chicks 2026-12-01 → feed purchases on 2026-12-03 and 2026-12-17 → deaths 3 (wk1) and 2 (wk3) → `daily()` through 2026-12-28 → confirm 2026-12-29 → feed 2027-01-05 → death 1 (wk6) → `daily()` → confirm 2027-01-19 → feed 2027-01-20 → sell all 494 in two invoices → asserts:
  - the Project is Completed and both slots are released;
  - total process loss across WOs == 6;
  - ERPNext's Gross Profit report filtered by project shows buying amount > 0 for those invoices;
  - `batch_metrics.profit == revenue − all purchases`.
- [ ] **Step 2:** Run the full suite: `bench --site livestock_test.localhost run-tests --app frappe_livestock` → all pass.
- [ ] **Step 3:** Update the README. Commit: `test: end-to-end broiler lifecycle; docs: README`.

---

## Spec coverage map

§6.1 → T1, T2 · §6.2 → T1, T3 · §6.3 → T1 · §7.1 → T4 · §7.2 → T6 · §7.3 → T5, T10 · §7.4 → T7, T10 · §7.5 → T5, T7, T8 · §7.6 → T8 · §7.7 → T9, T11 · §7.8 → T11 · §8 → T1–T11 · §12 findings → T2 (checklist not sub-ops), T3 (workstation per slot), T5 (weekly loss), T1 (capacity planning off), T8 (stamp in validate), T9 (app-computed cost).

**Plan-level calls (beyond the spec):** slot occupancy is held in app-maintained read-only Warehouse fields, not inferred from the stock ledger, because Selling-phase birds sit in the POS `selling_warehouse` while still physically in their grow slot. Stage batch IDs use `-DOC` / `-S{n}` so they stay species-neutral.
