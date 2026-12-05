# Livestock Dashboard API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give erpnext-dashboard everything it needs from frappe_livestock: date-aware read methods for a Farm overview page and a Batches page, a livestock purchase chain, logging deaths and confirming moves, and a hand-over document.

**Architecture:** A date-aware metrics core (`livestock/metrics.py`, `livestock/history.py`) computes every figure "as of" any date and over any period, with set-based SQL. Thin whitelisted wrappers in `api/dashboard.py` and `api/purchase.py` turn it into plain JSON in awesome_dashboard's style. The desk batch view and workspace cards move onto the same core.

**Tech Stack:** Frappe v16, ERPNext v16, Python 3.14, MariaDB. Tests run with `bench --site livestock_test.localhost run-tests --app frappe_livestock --module <module>` from `/home/gift/Documents/code-projects/frappe/v16`.

**Spec:** `docs/superpowers/specs/2026-12-04-livestock-dashboard-api-design.md` (approved 2026-12-04). Section numbers below (§n) refer to it.

## Global Constraints

- All new custom fields are named `livestock_*` and added to `frappe_livestock/fixtures/custom_field.json` (the fixture filter is `fieldname like livestock_%`). Fields on the app's own child doctype go in its doctype JSON.
- Dashboard methods return JSON-safe dicts: dates as `YYYY-MM-DD` strings, money as numbers in company currency (use `base_*` amounts), counts as integers, money rounded to 2 decimals, percentages to 1. No HTML.
- Read methods are `@frappe.whitelist(methods=["GET"])`; writes are `@frappe.whitelist(methods=["POST"])`.
- `as_of = min(to_date, today)`; `is_past = as_of < today`. §4.3 fields (`moves_due`, `move_due`, `resting_days`, `tasks_done`) are `None` when `is_past`.
- A batch is in a period when `placement_date <= to_date` and (`livestock_ended_on` is empty or `>= from_date`); `livestock_status = "Cancelled"` never.
- `grouping` ∈ `day | week | month | quarter`; weeks start on Sunday and are keyed by the bucket's first date; months and quarters by their first date. Anything else is refused.
- Dates are validated: ISO `YYYY-MM-DD`, `from_date <= to_date`; errors via `frappe.throw` with a clear message.
- Write `key`: required, 1 to 100 characters. A repeat key returns the first result; a key reused for a different batch or action is refused.
- The desk shows exactly what it shows today: every existing test keeps passing unchanged.
- Each commit message ends with the session's attribution lines.

## Review Focus

1. **A period with no birds at its start and none placed** (e.g. "Today" on an empty farm): `mortality_pct` is `0`, not a division error. Pinned in Task 5.
2. **Two companies on one site:** a batch of another company never appears in any method's response. Pinned in Task 4.
3. **A farm with many batches:** a page's query count doesn't grow with batches × days. Pinned in Task 3 (query count for 1 batch equals the count for 3 batches).
4. **A feed purchase dated before the named batch was placed, or after it ended:** refused with "{batch} was not on the farm on {date}", rather than charging a batch that didn't exist. Pinned in Task 6.
5. **An invoice in a foreign currency:** cost, revenue and inputs count in company currency. Pinned in Task 2.

---

### Task 1: Record when a batch ends

**Files:**
- Modify: `frappe_livestock/fixtures/custom_field.json` (add `Project.livestock_ended_on`: Date, read-only, insert after `livestock_receipt`)
- Modify: `frappe_livestock/livestock/selling.py:241` (`sell_out`)
- Create: `frappe_livestock/patches/backfill_livestock_ended_on.py`; Modify: `frappe_livestock/patches.txt` (`[post_model_sync]`)
- Test: `frappe_livestock/tests/test_selling.py`

**Interfaces:**
- Produces: `Project.livestock_ended_on` (Date or empty), set by `sell_out(project, on_date)` to `on_date`.

- [ ] **Step 1: Write the failing tests** in `test_selling.py`:
  - `test_sell_out_records_ended_on`: run a batch to selling (`run_to_selling`), sell every bird on `2027-01-22`; assert `frappe.db.get_value("Project", code, "livestock_ended_on")` is `getdate("2027-01-22")`.
  - `test_backfill_ended_on_uses_last_sale_or_death`: complete a batch, clear `livestock_ended_on`, run `backfill_livestock_ended_on.execute()`; assert it equals the latest posting date among its Sales/POS invoice rows and selling-death Material Issues.
- [ ] **Step 2: Run** `bench --site livestock_test.localhost run-tests --app frappe_livestock --module frappe_livestock.tests.test_selling`. Expected: the two new tests FAIL.
- [ ] **Step 3: Implement** the field, `sell_out` setting it in the same `set_value` as the status, and `execute()` in the patch: for each Completed livestock Project with an empty `livestock_ended_on`, set the latest posting date above (leave empty if none).
- [ ] **Step 4: Run** `bench --site livestock_test.localhost migrate` then the module again. Expected: PASS.
- [ ] **Step 5: Commit** `feat: record the date a batch sells out`.

### Task 2: As-of batch metrics, stays and occupancy

**Files:**
- Modify: `frappe_livestock/livestock/metrics.py` (`_card_deaths`, `_selling_deaths`, `_sales`, `_cost`, `batch_metrics`)
- Create: `frappe_livestock/livestock/history.py`
- Modify: `frappe_livestock/livestock/week_cards.py:304` (`week_summaries`)
- Test: `frappe_livestock/tests/test_metrics.py`, create `frappe_livestock/tests/test_history.py`

**Interfaces:**
- Produces:
  - `batch_metrics(project: str, as_of: str | None = None) -> dict`: same keys as today, every figure as of `as_of` (default today). Adds `"ended_on"` and `"stage"` (the stage item, or `"Selling"`).
  - `cost_as_of(projects: list[str], as_of: str) -> dict[str, float]`: §7 cost rule for many batches in one query pair.
  - `history.stays(project: str) -> list[dict]`: `[{"location", "stage", "from", "to"}]`, `to` is `None` for the current stay.
  - `history.location_as_of(project: str, as_of: str) -> str | None` and `history.status_as_of(project, as_of) -> str` (`Growing`, `Selling`, `Completed`, or `None` before placement).
  - `history.occupancy(company: str, as_of: str) -> dict[str, str | None]`: side → batch holding it.
  - `week_summaries(project, today, weeks, as_of=None)`: when `as_of` is given, status uses the rebuilt close date and `tasks_done` is `None` if `as_of < today`.

- [ ] **Step 1: Write the failing tests.**
  - `test_history.py::test_stays_follow_moves`: place on `2026-12-01`, confirm grow on `2026-12-29`, selling on `2027-01-19`; assert three stays with `from` dates `2026-12-01`, `2026-12-29`, `2027-01-19`, the first two `to` the day before the next, and the last `to` `None`.
  - `test_history.py::test_occupancy_selling_batch_holds_grow_side_until_ended`: as of a date between selling and sell-out, the grow side maps to the batch; as of the day after `ended_on`, it maps to `None`.
  - `test_history.py::test_location_and_status_as_of_past_date`: as of `2026-12-28` the batch is `Growing` in its brooder side; as of `2027-01-20` it is `Selling` at the shop.
  - `test_metrics.py::test_metrics_as_of_past_date`: in the existing full-cycle setup, `batch_metrics(CODE, "2027-01-21")` (the day before the sale) gives `sold == 0`, `revenue == 0`, and `alive == 495`; deaths logged after that date are excluded.
  - `test_metrics.py::test_cost_counts_receipt_then_invoice_difference_on_invoice_date`: a feed receipt of 100 on day 1, invoiced at 120 on day 5; `cost_as_of([CODE], day 3)` is 100 and `cost_as_of([CODE], day 5)` is 120.
  - `test_metrics.py::test_foreign_currency_counts_in_company_currency` (Review Focus 5): a USD feed invoice with conversion rate 2 and net 50 adds 100 to cost.
  - `test_week_cards.py::test_week_closed_after_as_of_shows_open`: with `as_of` before the card's close, the week reads `Open` and `tasks_done is None`.
- [ ] **Step 2: Run** `test_history`, `test_metrics`, `test_week_cards`. Expected: new tests FAIL; existing ones pass.
- [ ] **Step 3: Implement.**
  - Date filters: card deaths by `m.date <= as_of`; selling deaths, sales and invoices by `posting_date <= as_of`.
  - `cost_as_of`: invoices posted on or before `as_of`, plus each receipt row posted on or before `as_of` less what invoices posted on or before `as_of` billed. This is the existing SQL with both sides date-filtered and grouped by project.
  - `stays`: the placement receipt row's warehouse, then each submitted Manufacture Stock Entry with `project` set, ordered by `posting_date`, using its finished-goods row's `t_warehouse` and `item_code`. The last stay ends at `livestock_ended_on`.
  - `occupancy`: for each side of a house, which batch holds it on `as_of`. A batch holds the side of each stay. The side it leaves for the shop is held until `ended_on`.
  - Week close date: the earlier of the week's last day and the posting date of the move that ended its stage.
- [ ] **Step 4: Run** the three modules plus `test_api` (desk unchanged). Expected: PASS.
- [ ] **Step 5: Commit** `feat: batch metrics, stays and side occupancy as of any date`.

### Task 3: Period and daily flows

**Files:**
- Modify: `frappe_livestock/livestock/metrics.py`
- Test: `frappe_livestock/tests/test_metrics.py`

**Interfaces:**
- Produces:
  - `period_flows(projects: list[str], from_date: str, to_date: str) -> dict[str, dict]`: per batch `{"deaths", "sold", "revenue", "inputs_bought"}`.
  - `daily_flows(projects: list[str], from_date: str, to_date: str) -> dict[str, dict[str, dict]]`: per batch, per day (`YYYY-MM-DD`, only days with activity) the same four keys.
  - `inputs_bought` counts only items in the batch template's input groups, using the §7 cost rule (cost as of the end minus cost as of the day before the start).

- [ ] **Step 1: Write the failing tests.**
  - `test_period_flows_split_by_date`: deaths, a sale and a feed receipt on three different days; a period holding two of them returns exactly those two.
  - `test_period_inputs_add_up_to_cost`: over the batch's whole life, the sum of `inputs_bought` across the months plus the chick cost equals `batch_metrics(...)["cost_to_date"]`.
  - `test_flow_query_count_does_not_grow_with_batches` (Review Focus 3): wrap `frappe.db.sql` with a counter; `daily_flows` over 30 days issues the same number of queries for 1 batch as for 3.
- [ ] **Step 2: Run** `test_metrics`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** both functions with one grouped query per source (card deaths, selling deaths, invoice rows, cost), grouped by project and date.
- [ ] **Step 4: Run** `test_metrics`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: per-period and per-day batch flows`.

### Task 4: `batches_in_period` and `batch_detail`

**Files:**
- Create: `frappe_livestock/api/dashboard.py`
- Test: create `frappe_livestock/tests/test_dashboard_api.py`

**Interfaces:**
- Produces:
  - `_period(from_date, to_date) -> dict`: validates and returns `{"from_date", "to_date", "as_of", "is_past"}`.
  - `_batch_object(project, period, flows) -> dict`: the §6.2 entry, `{"batch", "template", "placement_date", "ended_on", "as_of": {...}, "in_period": {...}}`.
  - `batches_in_period(company, from_date, to_date) -> dict`: `{"period", "batches": [...]}`, oldest placement first.
  - `batch_detail(batch, from_date, to_date) -> dict`: `{"period", "batch", "weeks", "stays", "daily"}` as in §6.3.
  - `_move_due(project, as_of, is_past)`: `None` if past; `False` if nothing is due; otherwise `{"to", "due_on", "overdue"}`, where `overdue` uses `reminder_days_setting()` as `reminders.notify_due` does.

- [ ] **Step 1: Write the failing tests** on a seeded farm with a frozen today:
  - `test_batches_in_period_includes_running_and_ended_inside`: a batch that ended inside the range is listed; one that ended before it is not; one placed after it is not.
  - `test_batches_in_period_past_month_snapshot`: for last month, `period.is_past` is true, `as_of.alive` equals `batch_metrics(code, month_end)["alive"]`, and `as_of.move_due is None`.
  - `test_this_week_as_of_is_today`: `to_date` is after today, so `period.as_of == today` and `is_past` is false.
  - `test_other_company_batches_never_appear` (Review Focus 2): a batch in a second company is absent from both methods' output for the first company.
  - `test_batch_detail_weeks_stays_daily`: `weeks` has one row per template week; `stays` matches `history.stays`; `daily` has one row per day of the overlap, with `alive` falling by the day's deaths and sales.
  - `test_read_needs_project_read`: a user with only Company read gets `batches: []`; a user without Company read is refused; `batch_detail` on an unreadable batch raises `frappe.PermissionError`.
  - `test_bad_dates_refused`: `from_date > to_date` and `"2026-13-01"` each raise `frappe.ValidationError`.
- [ ] **Step 2: Run** `test_dashboard_api`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** both methods. Get batches with `frappe.get_list("Project", ...)` so permissions apply. Check company read with `frappe.has_permission("Company", "read", company, throw=True)`. Use `week_summaries(..., as_of=)`, `history.stays`, and `period_flows`/`daily_flows`. Weeks show the photo count, not the URLs.
- [ ] **Step 4: Run** `test_dashboard_api`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: dashboard batches and batch detail methods`.

### Task 5: `farm_overview`

**Files:**
- Modify: `frappe_livestock/api/dashboard.py`
- Test: `frappe_livestock/tests/test_dashboard_api.py`

**Interfaces:**
- Consumes: Task 4's `_period`, `_move_due`; Task 2's `occupancy`; Task 3's flows.
- Produces: `farm_overview(company, from_date, to_date, prev_from_date=None, prev_to_date=None, grouping="day") -> dict` with `period`, `cards`, `charts`, `housing`. The keys are exactly as in §6.1.

- [ ] **Step 1: Write the failing tests.**
  - `test_overview_cards_and_prev`: with a previous range, each card's `prev` is computed over that range; without one, every `prev` is `None`. `profit_completed.prev` and `moves_due.prev` are always `None`.
  - `test_profit_completed_only_counts_batches_ended_in_period`.
  - `test_charts_zero_filled_by_grouping`: for one month with `grouping="week"`, `charts.deaths` has one bucket per week, keyed by each Sunday (the first bucket keyed by `from_date`'s Sunday), with zeros where nothing happened. `alive` is the end-of-bucket snapshot.
  - `test_unknown_grouping_refused`: `grouping="year"` raises `frappe.ValidationError`.
  - `test_housing_past_period`: for a past range, a selling batch's grow side shows the batch, and every `resting_days` is `None`. For a current range, an empty side's `resting_days` equals the days since `livestock_last_emptied_on`.
  - `test_mortality_pct_empty_farm_is_zero` (Review Focus 1): no batches, `grouping="day"`, today only: `cards.mortality_pct.value == 0`.
- [ ] **Step 2: Run** `test_dashboard_api`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** `farm_overview`. Compute `mortality_pct` as §6.1 defines it, with a zero denominator giving 0. Group the housing per house (group warehouse with `livestock_house_role`) in the same order as `housing.housing_rows`.
- [ ] **Step 4: Run** `test_dashboard_api`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: dashboard farm overview method`.

### Task 6: Livestock purchases

**Files:**
- Modify: `frappe_livestock/fixtures/custom_field.json` (Purchase Invoice: `livestock_purchase` Check read-only, `livestock_request_key` Data read-only, unique)
- Create: `frappe_livestock/api/purchase.py`
- Modify: `frappe_livestock/livestock/birth.py` (place mixed-purchase input rows on the new batch), `frappe_livestock/hooks.py` (Purchase Invoice `validate` backstop)
- Test: create `frappe_livestock/tests/test_dashboard_purchase.py`

**Interfaces:**
- Produces:
  - `create_livestock_purchase(company, supplier, items, key, invoice_number=None, invoice_date=None) -> dict`: `{"purchase_order", "purchase_receipt", "purchase_invoice", "payment_entry", "batch"}`.
  - `cancel_livestock_purchase(purchase_invoice) -> dict`: `{"cancelled": [names]}`.
  - `amend_livestock_purchase(purchase_invoice, company, supplier, items, key, invoice_number=None, invoice_date=None) -> dict`: same shape as create.
  - `livestock_purchase_items(company) -> list[dict]`: `{"item_code", "item_name", "kind": "chicks" | "input", "template", "stock_uom"}`.
  - `purchase_batches(company) -> list[dict]`: `{"batch", "week", "location", "label"}`.
  - `birth.place_batch` additionally sets the new batch's `project` and slot on every input row of the same receipt, when the purchase is flagged as livestock (`doc.flags.livestock_purchase`).

- [ ] **Step 1: Write the failing tests:**
  - `test_feed_only_two_batches`: rows for two batches land on each batch's side with its project, on PO, PR and PI rows. Each batch's `cost_to_date` rises by its row.
  - `test_chicks_and_feed_feed_goes_to_new_batch`: the response `batch` is the new code, and the feed row's PR and PI rows carry it and its side.
  - `test_backdated_purchase_dates_batch_and_ledger`: with `invoice_date` 3 days ago, the batch's placement date and code use that date, and the PR's Stock Ledger Entries are posted on it.
  - Refusals, each raising `frappe.ValidationError` with no documents left behind:
    - a non-livestock item: "use a general purchase for {item}";
    - two chick rows;
    - a feed row without a batch and no chicks;
    - a feed row naming a batch alongside chicks;
    - a future `invoice_date`;
    - a duplicate `invoice_number` for the supplier;
    - no free side;
    - `test_feed_dated_outside_batch_life_refused` (Review Focus 4): "{batch} was not on the farm on {date}".
  - `test_same_key_twice_creates_once`: the second call returns the first response. Reusing the key with a different supplier is refused.
  - `test_cancel_and_amend_input_purchase`.
  - `test_amend_chick_purchase_before_activity_makes_new_batch`: the old batch is Cancelled.
  - `test_amend_chick_purchase_after_activity_refused_untouched`: after a death is logged, the amend raises, and every old document still has `docstatus == 1`.
  - `test_general_purchase_refused`: cancel and amend on a PI without `livestock_purchase` raise "this is a general purchase".
  - `test_awesome_amend_on_livestock_purchase_refused`: saving a PI whose `amended_from` is a livestock purchase, without the endpoint's flag, raises.
- [ ] **Step 2: Run** `test_dashboard_purchase`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Build the chain as awesome_dashboard's `create_full_purchase` does: PO, then PR from the PO rows, then PI from the PR (`update_stock = 0`), then a Cash Payment Entry using the company's default cash and payable accounts. Each document gets `set_posting_time = 1` and `invoice_date`.
  - Set `flags.livestock_purchase` on each document. Input rows get `project`, and the existing `route_input_rows` places them.
  - Everything runs in one savepoint, rolled back on any error. The endpoint's own validation runs before any insert, so a refusal creates nothing.
  - Amend checks that the receipt can be cancelled (`birth.before_receipt_cancel` rules) before cancelling anything.
  - Roles: Purchase Manager or System Manager.
- [ ] **Step 4: Run** `bench --site livestock_test.localhost migrate`, then `test_dashboard_purchase` and `test_birth`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: livestock purchase chain for the dashboard`.

### Task 7: Logging deaths and confirming moves

**Files:**
- Modify: `frappe_livestock/frappe_livestock/doctype/livestock_mortality_log/livestock_mortality_log.json` (`request_key` Data, read-only, hidden)
- Modify: `frappe_livestock/fixtures/custom_field.json` (Stock Entry: `livestock_request_key` Data read-only)
- Modify: `frappe_livestock/api/dashboard.py`, `frappe_livestock/livestock/week_cards.py:256` (`log_death` takes `request_key=None`), `frappe_livestock/livestock/selling.py:181` and `stage_change.py:61` (pass `request_key` through)
- Test: `frappe_livestock/tests/test_dashboard_api.py`

**Interfaces:**
- Produces:
  - `log_deaths(batch, qty, key, posting_date=None, reason=None) -> dict`: returns the §6.2 batch object as of today.
  - `move_preview(batch) -> dict | None`: the §13.1 shape, with `free_sides` and `suggested_side` (renamed from the domain's `free_slots`/`suggested_slot`) and `inputs` as `[{"item_code", "item_name", "qty", "uom"}]`.
  - `confirm_move(batch, posting_date, key, side=None) -> dict`: returns the §6.2 batch object as of today.
  - `_find_by_key(key) -> dict | None`: looks the key up across the mortality rows, Stock Entries and Purchase Invoices. Returns `{"action", "batch", "result"}` so a repeat returns the first result and a mismatch is refused. Task 6 uses it too.

- [ ] **Step 1: Write the failing tests:**
  - `test_log_deaths_growing_and_selling`: the growing case adds a card row; the selling case adds a Material Issue. Both return the updated batch.
  - `test_log_deaths_refusals`: `0`, `2.5`, more than alive, a future date, a closed week's date, and a completed batch, each with the desk's message.
  - `test_log_deaths_same_key_once`: two calls with one key leave one row, and the second returns the same object.
  - `test_move_preview_matches_desk`: equal to `stage_change.move_preview(code, today)` after renaming, and `None` when nothing is due.
  - `test_confirm_move_books_and_is_idempotent`: one Manufacture entry for two calls with the same key.
  - `test_confirm_move_refusals`: a future date, a missing side when `next_role` is set, a side not in `free_sides`, and no move due.
  - `test_writes_refused_for_read_only_user`: a user with Project read only gets `frappe.PermissionError` from `log_deaths`, `confirm_move` and `move_preview`.
- [ ] **Step 2: Run** `test_dashboard_api`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
  - Reuse the desk's checks by moving the body of `api.batch.log_mortality` into a shared `livestock` function both callers use.
  - Roles: deaths use `UI_ROLES`, moves use `STAGE_CHANGE_ROLES`, and both need Project write.
  - The key is checked first, inside the same transaction as the write.
- [ ] **Step 4: Run** `bench --site livestock_test.localhost migrate`, then `test_dashboard_api` and `test_api`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: log deaths and confirm moves from the dashboard, retry-safe`.

### Task 7b: The dashboard role

**Files:**
- Create: `frappe_livestock/livestock/dashboard_role.py`
- Modify: `frappe_livestock/install.py` (`after_install`, `after_migrate` call `ensure_dashboard_role_permissions()`), `frappe_livestock/api/dashboard.py`, `frappe_livestock/api/purchase.py` (role checks)
- Test: create `frappe_livestock/tests/test_dashboard_role.py`

**Interfaces:**
- Produces: `DASHBOARD_ROLE = "Awesome Dashboard User"`; `LIVESTOCK_DASHBOARD_PERMISSIONS: dict[str, dict]` (doctype → ptypes); `ensure_dashboard_role_permissions() -> None` (no-op unless awesome_dashboard is installed and the role exists); `has_dashboard_role() -> bool`.

- [ ] **Step 1: Write the failing tests:**
  - `test_role_gets_livestock_permissions`: after `ensure_dashboard_role_permissions()`, the role has every ptype in `LIVESTOCK_DASHBOARD_PERMISSIONS`. System Manager's existing permissions on those doctypes are unchanged, and running it twice changes nothing.
  - `test_dashboard_role_alone_runs_every_method`: a user whose only role is Awesome Dashboard User can call `farm_overview`, `batches_in_period`, `batch_detail`, `log_deaths`, `move_preview`, `confirm_move`, `create_livestock_purchase` (chicks + feed), `amend_livestock_purchase` and `cancel_livestock_purchase`.
  - `test_without_awesome_dashboard_nothing_is_granted`: with the role absent, the function does nothing and raises nothing.
- [ ] **Step 2: Run** `test_dashboard_role`. Expected: FAIL.
- [ ] **Step 3: Implement**, following awesome_dashboard's `ensure_dashboard_permissions` grant pattern (add_permission / update_permission_property, never Custom DocPerm fixtures). The dashboard methods' role checks accept `DASHBOARD_ROLE`; the desk methods are unchanged.
- [ ] **Step 4: Run** `test_dashboard_role`, `test_dashboard_api`, `test_dashboard_purchase` and `test_api`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: the dashboard role covers the livestock pages`.

### Task 8: Desk on the shared core, and documentation

**Files:**
- Modify: `frappe_livestock/api/batch.py` (`batch_overview`, `birds_alive_card`, `stage_changes_due_card` use `batch_metrics(..., today())` and `history`; behaviour unchanged)
- Create: `docs/dashboard-handover.md`
- Modify: `docs/user-guide.md` ("Who can do what" table), `README.md` (one line pointing to the hand-over)
- Test: existing `test_api`, `test_metrics`; full suite

- [ ] **Step 1:** Switch the desk methods onto the core. Run `test_api` and `test_metrics`. Expected: PASS with no test edits.
- [ ] **Step 2:** Write `docs/dashboard-handover.md` with the eight parts in §11 order, following the `mattpocock-skills:writing-for-agents` skill (load it first). Its example responses are copied from real output: load the demo farm with `bench --site livestock_test.localhost execute frappe_livestock.tests.factories.demo_batch`, call each method with `bench execute`, and paste trimmed responses. Include the §12.5 and §13.4 flows and the `livestock_purchase` routing rule for the purchase list.
- [ ] **Step 3:** In the user guide's roles table, add two rows:
  - "See the dashboard livestock pages | read access to Project and Company (e.g. Projects User) for the dashboard's reporting user"
  - "Log deaths, confirm moves or make livestock purchases from the dashboard | the Awesome Dashboard User role"
- [ ] **Step 4: Run** `ruff check frappe_livestock && ruff format --check frappe_livestock`, then the full suite: `bench --site livestock_test.localhost run-tests --app frappe_livestock`. Expected: all pass.
- [ ] **Step 5: Commit** `docs: dashboard hand-over and roles` (and `refactor: desk metrics on the shared core` separately if Step 1 changed code).

### Finish

- [ ] Run the ocr review on the branch (`ocr review --from version-16 --to HEAD --audience agent -f json`) and fix real findings until it reports none.
- [ ] Use superpowers:finishing-a-development-branch.
