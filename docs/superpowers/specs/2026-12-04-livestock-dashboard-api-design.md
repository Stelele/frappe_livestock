# Livestock dashboard API: design

Status: draft for owner review, 2026-12-04.

## 1. Why

Most customers follow their farm from the **erpnext-dashboard** app (Vue + .NET, the "Njeremoto
Dashboard"), not from the ERPNext desk. That app already has company feature toggles, and a
`livestock` feature ("Analytics pages for the Frappe livestock app") is seeded but has no pages yet.
Once the feature-toggle work is out, the `livestock` feature will switch on two pages:

- **Farm overview:** the overall picture of the farm.
- **Batches:** batch by batch, with rich information on each one.

Everything the app already tracks (the workspace cards and chart, the batch overview's tiles and
week table, the Housing view) must be available to those pages. The dashboard's browser calls
ERPNext directly, so the data has to come from whitelisted API methods in **frappe_livestock**.
This design covers those methods. The Vue pages are built later, in erpnext-dashboard.

## 2. Goals, non-goals, anti-goals

**Goals**
- Three read-only API methods, one per page plus one for opening a single batch (§6).
- A livestock purchase endpoint (create, cancel, amend) that builds the same document chain as the
  dashboard's quick purchase, with every row linked to its batch (§12).
- Logging deaths and confirming stage moves from the dashboard (§13).
- Every figure respects the dashboard's global date filter (§4).
- One shared, date-aware metrics core (§7). The ERPNext batch view and the workspace cards use it
  too, so the dashboard and the desk never disagree.
- A hand-over document (§11) that an agent working in the erpnext-dashboard repo can read to build
  the pages without reading this repo.

**Non-goals**
- The Vue pages and the feature gate in erpnext-dashboard.
- Other writes from the dashboard: ticking week tasks, the diary, photos, templates, houses and
  settings stay in the desk.
- Feed conversion and weights. There is no weight data until phase 2 of the main spec.

**Anti-goals** (failures even if it technically works)
- A figure that looks like it belongs to the chosen period but doesn't. Snapshot figures that
  can't be rebuilt for a past date come back empty, never as today's value (§4.3).
- Dashboard numbers that differ from the desk for the same batch and date.
- HTML in responses. The existing desk methods return rendered HTML; these return plain data.

## 3. How the dashboard talks to ERPNext today

- Every call is `GET /api/method/<dotted.path>` with `Authorization: token <key>`, made from the
  browser. The key belongs to an ERPNext Integration User. The dashboard's security design moves
  reads to a read-only reporting user (`njeremoto-reporting`).
- Methods live in the `awesome_dashboard` app and take `company`, `from_date`, `to_date`
  (`YYYY-MM-DD`). Card trend arrows come from a second range, `prev_from_date`/`prev_to_date`
  (see `dashboard_complete`). Charts take a grouping (`dashboard_bar_chart`:
  `day | week | month | quarter`).
- The global filter offers Today, Yesterday, This/Last Week, This/Last Month, This/Last Quarter and
  This/Last Year. Each becomes a start and end date (`PeriodUtilities.getPeriodDateRange`). The end
  date can be in the future ("This week" on a Wednesday ends on Saturday).
- `NumberCard` shows "–" when its value is `NaN` and hides the trend arrow when the change is
  `NaN`. A `null` from the API maps onto that.

## 4. Date rules (owner decisions)

### 4.1 Period figures
Totals over `from_date..to_date`, inclusive, by each document's posting date: chicks placed,
deaths, birds sold, revenue, inputs bought, and the chart series.

### 4.2 Snapshot figures
State of the farm **as of the end date**: `as_of = min(to_date, today)`. These figures:
- birds alive, per batch and farm-wide;
- each batch's status, stage, and location (side or shop);
- cost to date, cost per bird and profit to date, per batch;
- which sides were occupied, and by which batch.

### 4.3 Snapshot figures that come back empty for a past end date
When `as_of < today` these are `null` (the page shows "–"). Otherwise they have values.
- **Moves due or overdue.** A reminder from the past means nothing.
- **Days an empty side has rested.** Only the latest emptying date is stored
  (`Warehouse.livestock_last_emptied_on`).
- **Week-card tasks ticked.** Ticks carry no date.

### 4.4 Which batches a period covers
A batch is **in the period** when it was on the farm at any time during it:
`placement_date <= to_date` and (`ended_on` is empty or `ended_on >= from_date`).
Cancelled batches are never included.

`ended_on` is the sell-out date. The app doesn't store it today (sell-out only sets the status to
Completed), so this design adds it (§8).

## 5. Approaches

**A. One call per page plus one per batch (chosen by the owner).** Each page loads in one request,
the same way the Overview page loads through `dashboard_complete`. Adding a card means adding a
field to an existing response.

**B. One small call per card or chart.** Each piece can load on its own, but a page would make
about a dozen requests that repeat the same batch and date work, and there would be many more
methods to secure and keep in step.

**Ruled out: ERPNext's own Number Cards and Dashboard Charts.** They can't produce "as of" figures,
and the dashboard doesn't call them.

## 6. API

Module: `frappe_livestock/api/dashboard.py`. All methods are `@frappe.whitelist(methods=["GET"])`,
read-only, and return JSON-safe dicts (dates as `YYYY-MM-DD` strings, money as numbers in company
currency, counts as integers). Each validates its dates (`from_date <= to_date`, ISO format) and
throws a clear error otherwise.

Every response carries a `period` block so the page can label itself:

```json
"period": {"from_date": "2026-11-01", "to_date": "2026-11-30", "as_of": "2026-11-30", "is_past": true}
```

`is_past` is `as_of < today`, which is exactly when the §4.3 fields are `null`.

### 6.1 `farm_overview(company, from_date, to_date, prev_from_date=None, prev_to_date=None, grouping="day")`

```json
{
  "period": {...},
  "cards": {
    "placed":       {"value": 1000, "prev": 500},
    "deaths":       {"value": 37,   "prev": 22},
    "mortality_pct":{"value": 2.4,  "prev": 1.9},
    "sold":         {"value": 435,  "prev": 0},
    "revenue":      {"value": 3262.5, "prev": 0},
    "inputs_bought":{"value": 1840.0, "prev": 1200.0},
    "profit_completed": {"value": 792.5, "prev": null},
    "alive":        {"value": 1450, "prev": 980},
    "active_batches": {"value": 3, "prev": 2},
    "sides_occupied": {"value": 3, "total": 4, "prev": 2},
    "moves_due":    {"value": 1, "prev": null}
  },
  "charts": {
    "deaths":  [{"period": "2026-11-02", "value": 6}, ...],
    "sold":    [{"period": "2026-11-02", "qty": 40, "revenue": 300.0}, ...],
    "inputs":  [{"period": "2026-11-02", "amount": 450.0}, ...],
    "alive":   [{"period": "2026-11-02", "value": 1420}, ...]
  },
  "housing": [
    {"house": "Brooder", "role": "Brooder", "sides": [
      {"side": "Brooder Side A - SP", "batch": "BRL-2026-11-27", "resting_days": null},
      {"side": "Brooder Side B - SP", "batch": null, "resting_days": 9}
    ]}
  ]
}
```

- `prev` is the same figure for the previous range. It is `null` when no previous range was given,
  and always `null` for §4.3 figures and for `profit_completed`.
- `mortality_pct` = deaths in the period ÷ (birds alive at the start of the period + placed in the
  period) × 100, rounded to 1 decimal place.
- `profit_completed` = sum of whole-life profit of batches whose `ended_on` falls in the period.
  Running batches are left out because their profit isn't final.
- `alive`, `active_batches` and `sides_occupied` are snapshots as of the range's end. For `prev`
  that's the previous range's end.
- `moves_due` counts batches whose stage move is due or overdue, with the same definition as the
  desk "Stage changes due" card (due from the stage's last day). `overdue` in §6.2 uses the
  reminder's `stage_reminder_days`, as the desk reminder does. Both follow §4.3.
- `inputs_bought` is **feed and medicine only**: purchase rows of items in the batch template's input
  item groups. Chicks aren't inputs. Their cost is in `cost_to_date` and profit, and the `placed`
  card counts them. *(Builder's call; the owner may revise it.)*
- `housing` and `sides_occupied` use side occupancy (§7), not the batch's location: a Selling batch
  is at the shop but still holds its last grow-house side until it ends, as on the desk.
- Chart buckets cover the whole range with zeros where nothing happened. The `alive` series is the
  end-of-bucket snapshot. `grouping` is `day | week | month | quarter`, matching `dashboard_bar_chart`. Weeks start on the dashboard's week
  start (Sunday, moment's default) and are keyed by the bucket's first date.

### 6.2 `batches_in_period(company, from_date, to_date)`

Every batch in the period (§4.4), oldest placement first.

```json
{
  "period": {...},
  "batches": [{
    "batch": "BRL-2026-10-09",
    "template": "Broiler",
    "placement_date": "2026-10-09",
    "ended_on": null,
    "as_of": {
      "status": "Selling", "stage": "Selling", "location": "Farm Shop - SP",
      "age_days": 56, "week": 9,
      "alive": 50, "deaths": 15, "sold": 435,
      "cost_to_date": 2470.0, "cost_per_bird": 5.09,
      "revenue": 3262.5, "profit": 792.5,
      "move_due": null
    },
    "in_period": {"deaths": 3, "sold": 120, "revenue": 900.0, "inputs_bought": 150.0}
  }]
}
```

`as_of` holds the batch's whole-life figures up to the snapshot date, and `in_period` holds what
happened inside the range. `move_due` is `{"to": "Grow House", "due_on": "...", "overdue": true}`,
`false` when nothing is due, and `null` when the period is past (§4.3).

### 6.3 `batch_detail(batch, from_date, to_date)`

The rich view of one batch, for the drill-in from 6.2. The range decides `as_of` and which days the
daily series cover. The week table always shows the batch's whole life.

```json
{
  "period": {...},
  "batch": { ...the same object as one entry of 6.2... },
  "weeks": [{
    "week": 4, "start": "2026-10-30", "end": "2026-11-05", "status": "Closed",
    "stage": "Broiler Grower", "location": "Grow House Side A - SP",
    "deaths": 1, "tasks_done": 3, "tasks_total": 3, "photos": 2, "job_card": "PO-JOB00044"
  }],
  "stays": [
    {"location": "Brooder Side B - SP", "stage": "Day-Old Chick", "from": "2026-10-09", "to": "2026-10-29"},
    {"location": "Grow House Side A - SP", "stage": "Broiler Grower", "from": "2026-10-30", "to": "2026-11-26"},
    {"location": "Farm Shop - SP", "stage": "Broiler", "from": "2026-11-27", "to": null}
  ],
  "daily": [{"date": "2026-11-02", "deaths": 1, "sold": 0, "revenue": 0, "inputs_bought": 120.0, "alive": 470}]
}
```

- `weeks[].tasks_done` is `null` when the period is past (§4.3). Week status is shown as of
  `as_of`: a week that started after `as_of` is `Upcoming`; a week closed after `as_of` is `Open`.
  A week closes on the earlier of its last day and the stage move that ended its stage (the close
  date is rebuilt from those, not from the card's `modified`).
- `photos` is a count; the page links to the Job Card in ERPNext to see them.
- `daily` covers the overlap of the range and the batch's life, one row per day.

## 7. Shared as-of metrics core

`livestock/metrics.py` grows into the single source of every number above:

- `batch_metrics(project, as_of)` applies `as_of` to everything, not just age:
  - deaths: card mortality rows with `date <= as_of`, plus selling-phase death issues with
    `posting_date <= as_of`;
  - sold and revenue: invoices with `posting_date <= as_of`;
  - cost: purchase rows with `posting_date <= as_of` (invoices, plus the uninvoiced part of
    receipts, as today);
  - status, stage and location as of the date, from the stay history below.
- `period_flows(projects, from_date, to_date)` returns per-batch period totals, and
  `daily_flows(...)` the per-day series behind the charts. Both use set-based SQL over all batches at
  once, not one query per batch.
- **Cost has one rule, used for snapshots and periods alike.** Cost as of D = Purchase Invoice rows
  posted on or before D, plus the part of Purchase Receipt rows posted on or before D that no
  invoice posted on or before D has billed. Period cost (and `inputs_bought`) for a range is cost as
  of its end minus cost as of the day before its start. So a receipt counts on its receipt date,
  and if the invoice later bills a different amount, the difference lands on the invoice date.
  Period figures over a batch's life add up to its `cost_to_date`.
- `occupancy(as_of)` rebuilds which batch held each side on a date. A batch holds a side from moving
  in until its next stage move, except the side it leaves for the shop: that one is held until the
  batch's `ended_on`, matching `stage_change._confirm` and `selling.sell_out`.
- `stays(project)` rebuilds where a batch lived: the placement receipt's side from the placement
  date, then each stage-change Manufacture Stock Entry's target warehouse from its posting date. The
  stay ends the day before the next one starts, or on `ended_on`.

The desk batch view (`api.batch.batch_overview`) and the workspace cards switch to this core with
`as_of = today`, so the desk shows exactly what it shows now. The existing metrics tests keep
passing unchanged; new tests cover past dates.

## 8. Recording when a batch ends

- New custom field `Project.livestock_ended_on` (Date, read-only, beside `livestock_status`).
- `selling.sell_out(project, on_date)` sets it to `on_date` when it completes the batch.
- A migrate patch backfills Completed batches from their latest sale or selling-death posting date.
- ERPNext's own `Project.actual_end_date` isn't used: ERPNext's timesheet costing overwrites it.

## 9. Access

- Each method requires read permission on the company (`frappe.has_permission("Company", "read",
  company, throw=True)`). Batches are listed with `frappe.get_list("Project", ...)`, so a user only
  sees batches whose Project they may read (User Permissions and sharing apply).
- `batch_detail` checks read permission on that Project.
- No desk role check: the reporting user needs only read access to Project and Company. The rest of
  the data is read with SQL inside the method, the same way `awesome_dashboard` reads it.
- The user guide's roles table gains a row: "See the dashboard livestock pages: the Awesome
  Dashboard User role" (§9.1).

### 9.1 The dashboard role (owner decision, 2026-12-05)
awesome_dashboard creates the role **Awesome Dashboard User** and grants it what its own pages need.
frappe_livestock adds what the livestock methods need to **that same role**, so one role covers
every dashboard page:
- Done from this app, on `after_install` and `after_migrate`, only when awesome_dashboard is
  installed (and the role exists). It uses the same grant pattern as awesome_dashboard's
  `ensure_dashboard_permissions` (`frappe.permissions.add_permission` /
  `update_permission_property`, never Custom DocPerm fixtures), so standard roles keep their
  access. Idempotent.
- The grants are the doctype permissions every livestock dashboard method needs, read and write:
  Project, Job Card, Work Order, Production Plan, Stock Entry, Batch, BOM, Workstation, Livestock
  Template, Livestock Settings, and anything else the chain touches that awesome_dashboard doesn't
  already grant. The exact list is pinned by a test that runs every dashboard method as a user holding
  only this role.
- Every dashboard method accepts this role wherever it checked desk roles (§13.3). Desk methods keep
  their desk role checks unchanged.

## 10. Testing

- Unit tests per method on a seeded farm (the existing factories plus `run_to_selling`), with
  frozen dates:
  - a past month: snapshot figures match the farm as of that month's end, §4.3 fields are `null`;
  - "this week" running past today: `as_of` is today;
  - a batch that ended before the range is excluded, and one that ended inside it is included with
    its profit in `profit_completed`;
  - empty farm, and a range with no activity: zeros and full zero-filled chart buckets, no errors;
  - previous-range values for the trend arrows;
  - permission: a user without Project read sees no batches; a user without company read is refused.
- `batch_metrics(as_of=today)` equals what the desk shows for the demo batches.
- Bad input: `from_date > to_date`, a malformed date, an unknown grouping, an unknown batch.

## 11. Hand-over document for the erpnext-dashboard work

The pages are built later, by an agent (or developer) working in the erpnext-dashboard repo who
has not seen this repo or this conversation. This repo ships one document for them:
`docs/dashboard-handover.md`. It is written for that reader and kept in step with the API: any
change to a method's arguments or response updates it in the same commit.

It covers, in this order:

1. **What this is:** the `livestock` feature (already seeded in erpnext-dashboard), the two pages,
   the livestock purchase flow (§12.5), logging deaths and confirming moves (§13),
   (Farm overview, Batches with a drill-in to one batch), and that they ship after the
   feature-toggle work. The pages must be hidden, and must not call these methods, for companies
   without the feature, because sites without frappe_livestock don't have them.
2. **A short domain primer:** batch, stage, side and house, shop, the life of a batch from placement
   to sell-out, and what "deaths", "cost per bird" and "profit" mean. Enough to label a chart
   correctly, nothing about how the app works inside.
3. **The API contract** (read, purchase, deaths and move methods): each method's dotted path, arguments, and an example response taken from
   the tests' seeded farm. It also lists the error responses and when each one occurs.
4. **The date rules:** how each global-filter period maps to the arguments; period figures versus
   snapshot figures; `period.is_past`; and that `null` means "show –", never zero.
5. **Suggested mapping to the existing components:** which fields feed `NumberCard` (with `prev`
   for the trend arrow), which feed charts, and which feed tables. These are suggestions, not
   layout decisions.
6. **Access:** which ERPNext permissions the reporting user needs, and what a user without them
   gets back.
7. **Trying it out:** how to call each method against a dev site with an API token (`curl`
   examples), and how to get a demo farm onto a site.
8. **What isn't available, and why:** weights and feed conversion (later phase), other writes from the
   dashboard, task ticks and resting days for past dates.

The document follows the writing-for-agents guidance: facts and contracts first, no history of
how the design was reached.

## 12. Livestock purchases from the dashboard

### 12.1 Why its own endpoint
The dashboard's quick purchase (`awesome_dashboard.api.purchase.create_full_purchase`) posts one
warehouse for every row and no batch, so feed bought through it is charged to no batch. A backdated
purchase also gets today's date at submit and is relabelled afterwards, so chicks would start a
batch dated today. The owner chose a separate livestock endpoint over patching that flow: general
purchases stay exactly as they are, and livestock purchases are linked from the start.

### 12.2 Methods
Module `frappe_livestock/api/purchase.py`, all `@frappe.whitelist(methods=["POST"])`:

- `create_livestock_purchase(company, supplier, items, key, invoice_number=None, invoice_date=None)`
  builds Purchase Order → Purchase Receipt → Purchase Invoice → Payment Entry in one transaction
  and returns their names plus `batch` (the batch the purchase started, or `null`).
- `cancel_livestock_purchase(purchase_invoice)` cancels the chain in reverse order.
- `amend_livestock_purchase(purchase_invoice, company, supplier, items, key, invoice_number=None,
  invoice_date=None)` cancels the chain and creates a new one, in one transaction.

`items` is a list of `{item_code, qty, rate, batch?}`. `key` makes retries safe (§13.2). There is no warehouse argument: the app puts
every row where its batch is.

Lookups for the modal (`methods=["GET"]`):
- `livestock_purchase_items(company)`: the items allowed on a livestock purchase, each with its
  kind (`chicks` or `input`) and template.
- `purchase_batches(company)`: active batches, each with its week and current location, for the
  per-row batch picker (the same data as the desk picker).

### 12.3 Rules
- Only livestock items are allowed: a template's stocking item (kind `chicks`), or an item in a
  template's input item groups (kind `input`). Anything else is refused with "use a general
  purchase for {item}".
- At most one chick row (one purchase starts at most one batch, as with receipts in the desk).
- **With a chick row:** every input row goes to the batch those chicks start (owner decision). Input
  rows must not name a batch; a row naming one is refused, so nobody believes it went elsewhere. The
  modal shows the warning in §12.5.
- **Without a chick row:** every input row must name an active batch. Nothing is guessed.
- The batch's side is decided when the receipt is submitted, exactly as for desk receipts. A
  purchase with chicks is refused if the first house has no free side.
- Dates: `invoice_date` defaults to today, may not be in the future, and is set with
  `set_posting_time = 1` on every document, so documents are dated correctly from the start.
- Payment: the same Cash payment as awesome_dashboard's `_create_payment_entry` (the company's
  default cash and payable accounts, Mode of Payment "Cash").
- Duplicate supplier invoice numbers are refused, as in awesome_dashboard.
- The Purchase Invoice gets a new read-only check field `livestock_purchase = 1`, so the dashboard
  can tell livestock purchases apart in its purchase list.

### 12.4 Cancel and amend
- `cancel_livestock_purchase` and `amend_livestock_purchase` refuse a Purchase Invoice without
  `livestock_purchase`, with "this is a general purchase".
- awesome_dashboard's `amend_full_purchase` must not be used on a livestock purchase: it would
  rebuild the chain without batch links. (Its `cancel_full_purchase` is harmless: cancelling loses
  nothing, and the receipt-cancel rule still applies.) frappe_livestock can't change
  awesome_dashboard, so the hand-over document makes the dashboard route by the `livestock_purchase`
  flag. As a backstop, the app refuses to save a Purchase Invoice whose `amended_from` is a
  livestock purchase unless the livestock endpoint created it. awesome_dashboard's amend sets
  `amended_from` and rolls back its whole transaction on an error, so the old chain survives.
- A purchase whose chicks started a batch can be cancelled or amended only while that batch has no
  activity (the existing receipt-cancel rule). The amend checks this **before** cancelling anything
  and refuses with the same message, so a refused amend leaves every document as it was.
- Amending a chick purchase creates a new batch (with a new code if the date changed). The old one
  is cancelled with its receipt, as in the desk.

### 12.5 The dashboard flow (built later, described in the hand-over)
- With the `livestock` feature on, **Quick purchase** asks *Livestock* or *General*. *General*
  opens today's modal and awesome_dashboard. *Livestock* opens the livestock modal.
- Livestock modal: supplier, invoice number, date, and rows of item, qty and rate. Input rows show a
  batch picker, which is hidden once a chick row is added. With a chick row present, the modal shows:
  "Feed and medicine on this purchase will be charged to the new batch these chicks start."
- The purchase list sends Cancel and Amend for rows with `livestock_purchase` to the livestock
  methods.

### 12.6 Tests
- Create: chick-only, input-only (two batches, one row each), and mixed (inputs land on the new
  batch's side with its project on the receipt and invoice rows). Checks that each batch's cost
  includes its rows.
- Backdated create: the batch's placement date and code use `invoice_date`, and the stock ledger is
  posted on that date.
- Refusals: a non-livestock item, two chick rows, an input row without a batch (no chicks), an input
  row naming a batch alongside chicks, a future date, a duplicate invoice number, no free side.
- Cancel and amend: an input purchase; a chick purchase before any activity (batch cancelled, new
  batch on amend); a chick purchase after activity (refused, nothing changed); a general purchase
  refused; awesome_dashboard's amend on a livestock purchase is refused and
  leaves the old chain in place.

## 13. Logging deaths and confirming moves from the dashboard

### 13.1 Methods
In `frappe_livestock/api/dashboard.py`, with the same rules and the same domain code as the desk
buttons (`api.batch.log_mortality`, `stage_change.move_preview`, `stage_change.confirm`):

- `log_deaths(batch, qty, key, posting_date=None, reason=None)` (POST). While the batch is growing,
  the deaths go on the week card holding that date. While it is selling, they are written off from
  the shop stock. It refuses a whole-number check failure, zero, more birds than are alive, a
  future date, a closed week's date, and an inactive batch, with the desk's messages. It returns the
  batch object from §6.2, as of today.
- `move_preview(batch)` (GET) returns what confirming would book, as data:
  `{"from_stage", "to_stage", "next_role", "due_on", "overdue", "alive", "stage_deaths",
  "inputs": [{"item_code", "item_name", "qty", "uom"}], "free_sides": [...], "suggested_side"}`,
  or `null` when no move is due. `next_role` is `null` for the move to selling, which needs no side.
- `confirm_move(batch, posting_date, key, side=None)` (POST) books the move as the desk does.
  `posting_date` may not be in the future. `side` is required when `next_role` is set and must be one
  of `free_sides`. It returns the batch object from §6.2.

### 13.2 Retries are safe
A phone on a bad connection may send the same request twice. Every dashboard write (`log_deaths`,
`confirm_move`, `create_livestock_purchase`, `amend_livestock_purchase`) takes a `key` (the caller's
id for that action, up to 100 characters, as awesome_dashboard's `post_expense_batch` does). A
repeat with a key already used returns the first call's result and does nothing else.
- The key is stored on what the call created: a new `request_key` column on the mortality row and on
  the selling-death Stock Entry, on the move's Manufacture Stock Entry, and on the livestock Purchase
  Invoice.
- Reusing a key for a different batch or action is refused.

### 13.3 Access
These are writes, so they follow the desk's roles, not just read access:
- `log_deaths`: the same roles as the desk's Log mortality (Manufacturing User, Manufacturing
  Manager, Stock User or System Manager), plus write access to the batch's Project.
- `confirm_move` and `move_preview`: the desk's move roles (Manufacturing User, Stock Manager or
  System Manager), plus write access to the Project.
- The livestock purchase methods: Purchase Manager or System Manager, plus the rights ERPNext checks
  on each document in the chain.
- In every case, the **Awesome Dashboard User** role (§9.1) is enough on its own.

The dashboard's read-only reporting user can't call any of these. In the dashboard's security
design, writes go through the operations user, which only Admins get. The hand-over document says
to show these buttons to Admins only, and to show ERPNext's "Not permitted" message if a call is
refused anyway.

### 13.4 Dashboard flow (built later, described in the hand-over)
- On the Batches page and in `batch_detail`: **Log deaths** (number, date defaulting to today,
  optional reason) on any active batch.
- When `move_due` is set: **Move to {next role}** opens a confirm showing `move_preview`: birds
  moving, deaths in the stage, the feed and medicine that will be used up, the date (today or
  earlier), and the side, defaulting to `suggested_side`. With no free side, the confirm is disabled
  and says "No free side: empty one first."
- After either action, the page reloads its data.

### 13.5 Tests
- `log_deaths` growing and selling, each refusal above, and the same key sent twice records the
  deaths once.
- `move_preview` matches the desk's preview for the same batch. `confirm_move` books the move;
  refusals for a future date, a missing or taken side, and no move due; the same key sent twice
  moves once.
- Permission: the reporting-style user (Project read only) is refused on every write.

## 14. Left to the builder

- Query shapes and indexes, provided each page stays one request and per-batch work isn't a query
  per batch per day.
- How to expose the moves-due logic that today lives in the reminder code for reuse in §6.
- Exact rounding beyond the values pinned above (money to 2 decimal places, percentages to 1).
