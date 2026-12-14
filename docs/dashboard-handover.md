# Livestock dashboard hand-over

This is the contract for the two livestock pages in **erpnext-dashboard**, the livestock purchase
flow, and the death and move buttons. It is written for a developer or agent working in the
erpnext-dashboard repo who has no access to this one. Everything here is served by the
`frappe_livestock` app; no livestock logic is built in erpnext-dashboard.

Keep this document in step with the API: when a method's arguments or response change, change this
file in the same commit.

---

## 1. What this is

erpnext-dashboard already seeds a `livestock` feature. When it is on for a company, the dashboard
gains:

- **Farm overview** — one page of cards, charts and house occupancy.
- **Batches** — a table of batches in the selected period, with a drill-in to one batch.
- **Quick purchase → Livestock** — chicken, feed and medicine purchases that stay linked to a batch.
- **Log deaths** and **Move to {next role}** — the two write actions, on the Batches page and in the
  batch drill-in.

The pages ship after the feature-toggle work. When the `livestock` feature is off for the current
company, hide the pages and do not call these methods: a site without `frappe_livestock` does not
have them at all.

The methods live in two modules:

| Module | Methods |
| --- | --- |
| `frappe_livestock.api.dashboard` | `farm_overview`, `batches_in_period`, `batch_detail`, `log_deaths`, `move_preview`, `confirm_move`, `bird_prices`, `set_bird_price` |
| `frappe_livestock.api.purchase` | `livestock_purchase_items`, `purchase_batches`, `create_livestock_purchase`, `amend_livestock_purchase`, `cancel_livestock_purchase` |

### 1.1 The purchase flow

1. **Quick purchase** asks **Livestock** or **General**. *General* keeps today's modal and calls
   awesome_dashboard. *Livestock* opens the livestock modal and calls the methods in §3.
2. **Livestock modal:** supplier, invoice number, date, and rows of item, quantity and rate. Input
   rows show a batch picker. Adding a chick row hides every batch picker, because the chicks decide
   the batch. With a chick row present, show this line:

   > Feed and medicine on this purchase will be charged to the new batch these chicks start.

3. **Purchase list:** for each row, read the Purchase Invoice's `livestock_purchase` check field.
   Rows with `livestock_purchase = 1` send **Cancel** to `cancel_livestock_purchase` and **Amend**
   to `amend_livestock_purchase`. Rows without it keep awesome_dashboard's general purchase flow.

   awesome_dashboard's `amend_full_purchase` must never run on a livestock purchase: it rebuilds
   the chain without the batch links. `cancel_full_purchase` is harmless but the livestock endpoint
   is still the right call. As a backstop the app refuses to save a Purchase Invoice amended from a
   livestock purchase unless the livestock endpoint created it.

### 1.2 Log deaths and confirm a move

- **Log deaths** appears on the Batches page and in `batch_detail` for any batch whose status is
  Growing or Selling. It takes a number, a date defaulting to today, and an optional reason.
- When a batch's `as_of.move_due` is set (§3.1), show **Move to {next role}** (humanise
  `move_due.to`). Opening it shows the `move_preview` data: birds moving, deaths in the current
  stage, the feed and medicine that will be used up, the date (today or earlier), and a side
  defaulting to `suggested_side`.
- When `move_preview.free_sides` is empty, disable the confirm and show **"No free side: empty one
  first."**
- When `next_role` is `null`, the move is to selling: show no side picker.
- After a successful log or move, reload the page's data.

---

## 2. Domain primer

Enough to label a chart and a column correctly.

| Term | Meaning |
| --- | --- |
| **Batch** | One group of birds placed together, held as an ERPNext Project. The batch code is `{prefix}-{placement date}` (e.g. `T-BRL-2026-11-05`). |
| **Stage** | A phase of the template, e.g. Day-Old Chick → Broiler Grower → Broiler. Each stage has its own stock item. |
| **House** | A group Warehouse with a role such as Brooder or Grow House. |
| **Side** | A child Warehouse under a house. One batch occupies a side at a time. The dashboard calls it a side; the API field is `side`. |
| **Shop** | The selling warehouse. Finished birds move there before sale. A Selling batch keeps its last grow-house side until it ends, as on the desk. |
| **Placement** | The chick receipt that starts a batch on its placement date. |
| **Stage move** | Moving the birds to the next stage's house (grow house, then selling). Confirming it books a stock entry. |
| **Sell-out** | The batch's last birds are sold. The batch becomes Completed and gets an `ended_on` date; its profit is now final. |

**The life of a batch:** placement → weekly Job Cards (tasks, deaths, photos) → stage moves →
sales from the shop → sell-out.

| Figure | Definition |
| --- | --- |
| **alive** | Birds placed, minus deaths and birds sold up to the snapshot date. |
| **deaths** | Birds lost. Counted on week cards while growing; written off shop stock while selling. |
| **sold / revenue** | Birds sold and the money from them, from sales invoices posted on or before the snapshot. |
| **cost_to_date** | Purchase cost of the batch's chicks, feed and medicine up to the snapshot. |
| **cost_per_bird** | `cost_to_date` ÷ `alive`. It rises as feed is bought and falls as birds are sold. |
| **profit** | `revenue` − `cost_to_date`. A running batch's profit is not final; only a completed batch's whole-life profit is. |

---

## 3. The API contract

Paths below are relative to the site root; prefix `/api/method/`. Every read is a `GET`; every
write is a `POST`. Dates are `YYYY-MM-DD` strings, money is a number in company currency (2
decimals), and counts are integers.

The three read methods carry a `period` block (see §4). The two purchase lookups return bare lists.
The write methods return either a batch object (as of today) or the purchase chain's names.

Examples are trimmed from a real seeded demo farm (see §7). Long arrays keep the first row and say
how many more; every key is shown.

### 3.1 `farm_overview`

```
GET frappe_livestock.api.dashboard.farm_overview
  company, from_date, to_date,
  prev_from_date=None, prev_to_date=None, grouping="day"
```

`grouping` is `day`, `week`, `month` or `quarter`. Pass the previous period to get trend arrows.

```json
{
  "period": {"from_date": "2026-11-01", "to_date": "2026-12-05", "as_of": "2026-12-05", "is_past": false},
  "cards": {
    "placed":          {"value": 500, "prev": 300},
    "deaths":          {"value": 9, "prev": 0},
    "mortality_pct":   {"value": 1.1, "prev": 0.0},
    "sold":            {"value": 120, "prev": 0},
    "revenue":         {"value": 720.0, "prev": 0.0},
    "inputs_bought":   {"value": 910.0, "prev": 0.0},
    "profit_completed":{"value": 0.0, "prev": null},
    "alive":           {"value": 671, "prev": 300},
    "active_batches":  {"value": 2, "prev": 1},
    "sides_occupied":  {"value": 2, "total": 4, "prev": 1},
    "moves_due":       {"value": 1, "prev": null}
  },
  "charts": {
    "deaths": [{"period": "2026-11-01", "value": 3}, {"period": "2026-11-08", "value": 3}, {"period": "2026-11-15", "value": 1}, {"period": "2026-11-22", "value": 2}, {"period": "2026-11-29", "value": 0}],
    "sold":   [{"period": "2026-11-01", "qty": 0, "revenue": 0.0}, {"period": "2026-11-08", "qty": 0, "revenue": 0.0}, {"period": "2026-11-15", "qty": 0, "revenue": 0.0}, {"period": "2026-11-22", "qty": 120, "revenue": 720.0}, {"period": "2026-11-29", "qty": 0, "revenue": 0.0}],
    "inputs": [{"period": "2026-11-01", "amount": 0.0}, {"period": "2026-11-08", "amount": 0.0}, {"period": "2026-11-15", "amount": 910.0}, {"period": "2026-11-22", "amount": 0.0}, {"period": "2026-11-29", "amount": 0.0}],
    "alive":  [{"period": "2026-11-01", "value": 797}, {"period": "2026-11-08", "value": 794}, {"period": "2026-11-15", "value": 793}, {"period": "2026-11-22", "value": 671}, {"period": "2026-11-29", "value": 671}]
  },
  "housing": [
    {"house": "T-Brooder House - _TC", "role": "T-Brooder", "sides": [
      {"side": "T-Brooder Side A - _TC", "batch": "T-BRL-2026-11-05", "occupied": true, "resting_days": null},
      {"side": "T-Brooder Side B - _TC", "batch": null, "occupied": false, "resting_days": 34}
    ]},
    {"house": "T-Grow House - _TC", "role": "T-Grow House", "sides": [
      {"side": "T-Grow Side A - _TC", "batch": "T-BRL-2026-10-01", "occupied": true, "resting_days": null},
      {"side": "T-Grow Side B - _TC", "batch": null, "occupied": false, "resting_days": 34}
    ]}
  ]
}
```

- `cards.*.value` is the figure; `prev` is the same figure for the previous range, `null` when no
  previous range was given.
- `mortality_pct` = period deaths ÷ (birds alive on the day before the range + birds placed in the
  range) × 100, rounded to 1 decimal.
- `inputs_bought` counts feed and medicine only; chicks are not inputs.
- `alive`, `active_batches` and `sides_occupied` are snapshots as of `period.as_of`.
  `sides_occupied` divides by `total`.
- `moves_due` counts batches whose stage move is due or overdue, using the stage reminder's
  `stage_reminder_days`.
- `housing[].sides[].resting_days` is the days an empty side has rested, or `null` (past period,
  occupied side, or never emptied). A side whose batch the caller may not read shows `"batch": null`
  while `occupied` stays true.
- Charts are zero-filled from the range's start to `as_of`: a range that runs past today stops at
  the bucket holding today, with no points for the days still to come. Weeks start on Sunday and
  are keyed by the bucket's first date. `alive` is the end-of-bucket snapshot, never past `as_of`.

### 3.2 `batches_in_period`

```
GET frappe_livestock.api.dashboard.batches_in_period
  company, from_date, to_date
```

Every batch on the farm at any time in the range, oldest placement first.

```json
{
  "period": {"from_date": "2026-11-01", "to_date": "2026-11-30", "as_of": "2026-11-30", "is_past": true},
  "batches": [
    {
      "batch": "T-BRL-2026-10-01",
      "template": "T-Broiler",
      "placement_date": "2026-10-01",
      "ended_on": null,
      "as_of": {
        "status": "Selling", "stage": "Selling", "location": "T-Shop - _TC",
        "age_days": 60, "week": 9, "alive": 180, "deaths": 0, "sold": 120,
        "cost_to_date": 300.0, "cost_per_bird": 1.0, "revenue": 720.0, "profit": 420.0,
        "move_due": null
      },
      "in_period": {"deaths": 0, "sold": 120, "revenue": 720.0, "inputs_bought": 0.0}
    },
    … 1 more batch
  ]
}
```

- `as_of` holds whole-life figures up to the snapshot date.
- `as_of.stage` is the desk's stage label: the stage item the batch is being grown **into**
  (`Selling` once selling, `null` when cancelled). It is not the item the birds are held as; see
  `weeks[].stage` and `stays[].stage` in 3.3. `as_of.location` is `null` once the batch sold out.
- `ended_on` is `null` when the batch ended after `period.as_of`: it is snapshot-relative. Use today's
  call to learn the real end date.
- `in_period` holds what happened inside `from_date..to_date`.
- `move_due` is `{"to": "Grow House", "due_on": "2026-12-04", "overdue": false}` when a move is due,
  `false` when none is due, and `null` for a past period.

### 3.3 `batch_detail`

```
GET frappe_livestock.api.dashboard.batch_detail
  batch, from_date, to_date
```

The rich view of one batch. The range decides `as_of` and the `daily` days; `weeks` and `stays`
cover the batch's whole life. Hand it the `batch` code from 3.2.

```json
{
  "period": {"from_date": "2026-11-01", "to_date": "2026-11-30", "as_of": "2026-11-30", "is_past": true},
  "batch": {
    "batch": "T-BRL-2026-11-05", "template": "T-Broiler",
    "placement_date": "2026-11-05", "ended_on": null,
    "as_of": {
      "status": "Growing", "stage": "T-Broiler Grower", "location": "T-Brooder Side A - _TC",
      "age_days": 25, "week": 4, "alive": 491, "deaths": 9, "sold": 0,
      "cost_to_date": 1310.0, "cost_per_bird": 2.67, "revenue": 0.0, "profit": -1310.0,
      "move_due": null
    },
    "in_period": {"deaths": 9, "sold": 0, "revenue": 0.0, "inputs_bought": 910.0}
  },
  "weeks": [
    {"week": 1, "start": "2026-11-05", "end": "2026-11-11", "status": "Closed",
     "stage": "T-Day-Old Chick", "location": "T-Brooder Side A - _TC", "deaths": 3,
     "tasks_done": null, "tasks_total": 1, "photos": 1, "job_card": "PO-JOB00069"},
    … 6 more weeks
  ],
  "stays": [
    {"location": "T-Brooder Side A - _TC", "stage": "T-Day-Old Chick", "from": "2026-11-05", "to": null}
  ],
  "daily": [
    {"date": "2026-11-05", "deaths": 0, "sold": 0, "revenue": 0.0, "inputs_bought": 0.0, "alive": 500},
    … 25 more days
  ]
}
```

- `batch.ended_on` follows §3.2's snapshot rule: `null` when the batch ended after `as_of`.
- `weeks[].status` is `Upcoming`, `Open` or `Closed` as of `as_of`. `tasks_done` is `null` for a
  past period; that is why this example has `null` while `tasks_total` is a number.
- `weeks[].photos` is a count; link to the Job Card in ERPNext to see them.
- `stays` is where the batch lived, oldest first; `to` is `null` for the current stay.
- `weeks[].stage` and `stays[].stage` are the stock item the birds were **held as** (e.g.
  `T-Day-Old Chick` in the brooder), while `batch.as_of.stage` is the item they are being grown into
  (`T-Broiler Grower`). Label them differently on one page. An upcoming week has `stage` and
  `location` `null`.
- `daily` covers the overlap of the range and the batch's life, one row per day, `alive` at the
  day's end.

### 3.4 Purchase lookups

```
GET frappe_livestock.api.purchase.livestock_purchase_items
  company
```

The items the livestock modal may offer. `kind` is `chicks` or `input`.

```json
[
  {"item_code": "T-Day-Old Chick", "item_name": "T-Day-Old Chick", "kind": "chicks", "template": "T-Broiler", "stock_uom": "Nos", "buying_rate": 0.85},
  {"item_code": "T-Feed", "item_name": "T-Feed", "kind": "input", "template": "T-Broiler", "stock_uom": "Nos", "buying_rate": 22.0},
  {"item_code": "T-Medicine", "item_name": "T-Medicine", "kind": "input", "template": "T-Broiler", "stock_uom": "Nos", "buying_rate": null}
]
```

`template` is `null` on a shared input item. `stock_uom` is for display. `buying_rate` is the item's
current price on the buying price list (§3.11), or `null` when it has none: start a new row's rate
from it, as the general purchase form does.

```
GET frappe_livestock.api.purchase.purchase_batches
  company
```

The active batches for the per-row picker, with a ready-made label.

```json
[
  {"batch": "T-BRL-2026-10-01", "week": 10, "location": "T-Shop - _TC", "label": "T-BRL-2026-10-01 · wk10 · T-Shop - _TC"},
  {"batch": "T-BRL-2026-11-05", "week": 5, "location": "T-Brooder Side A - _TC", "label": "T-BRL-2026-11-05 · wk5 · T-Brooder Side A - _TC"}
]
```

### 3.5 `create_livestock_purchase`

> The write and move-preview examples (3.5–3.10) were captured before the farm's re-seed, so their
> figures may not match a fresh seed; the response shapes are what matter.

```
POST frappe_livestock.api.purchase.create_livestock_purchase
  company, supplier, items, key,
  invoice_number=None, invoice_date=None
```

`items` is a list of `{item_code, qty, rate, batch?}`. There is no warehouse argument: every row
lands where its batch is. Returns the chain's names and the batch the chicks started.

```json
{
  "purchase_order": "PUR-ORD-2026-00009",
  "purchase_receipt": "MAT-PRE-2026-00038",
  "purchase_invoice": "ACC-PINV-2026-00006",
  "payment_entry": "ACC-PAY-2026-00009",
  "batch": "T-BRL-2026-12-05"
}
```

`batch` is `null` for an input-only purchase. Rules:

- Only livestock items are allowed: a template's stocking item (`chicks`) or an item in a
  template's input item groups (`input`).
- At most one chick row.
- **With chicks:** every input row goes to the new batch; input rows must leave `batch` empty.
- **Without chicks:** every input row must name an active batch.
- `invoice_date` defaults to today and may not be in the future. A backdated purchase places the
  batch and posts the stock on that date.
- A chick purchase is refused when the first house has no free side.
- Duplicate supplier invoice numbers are refused.
- The Purchase Invoice gets `livestock_purchase = 1`.
- Each row with a rate above 0 saves that rate as the item's buying price (§3.11), as
  awesome_dashboard's purchase does. An amend does the same with its new rates; a refused or failed
  call leaves the old price.

### 3.6 `amend_livestock_purchase`

```
POST frappe_livestock.api.purchase.amend_livestock_purchase
  purchase_invoice, company, supplier, items, key,
  invoice_number=None, invoice_date=None
```

Cancels the chain and builds a replacement in one transaction. A chick purchase gets a new batch
(with a new code if the date changed).

```json
{
  "purchase_order": "PUR-ORD-2026-00010",
  "purchase_receipt": "MAT-PRE-2026-00039",
  "purchase_invoice": "ACC-PINV-2026-00006-1",
  "payment_entry": "ACC-PAY-2026-00010",
  "batch": "T-BRL-2026-12-05-2"
}
```

A purchase whose chicks started a batch can be amended only while that batch has no activity (no
submitted week card, no deaths). The check runs before anything is cancelled, so a refused amend
leaves every document as it was.

### 3.7 `cancel_livestock_purchase`

```
POST frappe_livestock.api.purchase.cancel_livestock_purchase
  purchase_invoice
```

Cancels the chain newest first.

```json
{"cancelled": ["ACC-PAY-2026-00010", "ACC-PINV-2026-00006-1", "MAT-PRE-2026-00039", "PUR-ORD-2026-00010"]}
```

A purchase whose chicks started a batch can be cancelled only until that batch has activity. Both
cancel and amend refuse a Purchase Invoice without `livestock_purchase`.

### 3.8 `log_deaths`

```
POST frappe_livestock.api.dashboard.log_deaths
  batch, qty, key, posting_date=None, reason=None
```

Records deaths and returns the batch object from 3.2, as of today.

```json
{
  "batch": "T-BRL-2026-11-05", "template": "T-Broiler",
  "placement_date": "2026-11-05", "ended_on": null,
  "as_of": {
    "status": "Growing", "stage": "T-Broiler", "location": "T-Grow Side B - _TC",
    "age_days": 30, "week": 5, "alive": 487, "deaths": 13, "sold": 0,
    "cost_to_date": 1370.0, "cost_per_bird": 2.81, "revenue": 0.0, "profit": -1370.0,
    "move_due": false
  },
  "in_period": {"deaths": 4, "sold": 0, "revenue": 0.0, "inputs_bought": 60.0}
}
```

`posting_date` defaults to today. While growing, the deaths go on the week card holding that date;
while selling, they are written off shop stock. `qty` must be a whole number greater than zero and
no more than the birds alive; the date may not be in the future or on a closed week.

### 3.9 `move_preview`

```
GET frappe_livestock.api.dashboard.move_preview
  batch
```

What confirming the due move would book, or `null` when no move is due.

```json
{
  "from_stage": "T-Day-Old Chick",
  "to_stage": "T-Broiler Grower",
  "next_role": "T-Grow House",
  "due_on": "2026-12-04",
  "overdue": false,
  "alive": 98,
  "stage_deaths": 2,
  "inputs": [],
  "free_sides": ["T-Grow Side A - _TC"],
  "suggested_side": "T-Grow Side A - _TC"
}
```

`inputs` lists `{item_code, item_name, qty, uom}` for the feed and medicine the move consumes.
`next_role` is `null` for the move to selling. When no side is free, `free_sides` is `[]` and
`suggested_side` is `null`:

```json
{"from_stage": "T-Day-Old Chick", "to_stage": "T-Broiler Grower", "next_role": "T-Grow House", "due_on": "2026-12-04", "overdue": false, "alive": 98, "stage_deaths": 2, "inputs": [], "free_sides": [], "suggested_side": null}
```

### 3.10 `confirm_move`

```
POST frappe_livestock.api.dashboard.confirm_move
  batch, posting_date, key, side=None
```

Books the move and returns the batch object from 3.2, as of today.

```json
{
  "batch": "T-BRL-2026-11-07", "template": "T-Broiler",
  "placement_date": "2026-11-07", "ended_on": null,
  "as_of": {
    "status": "Growing", "stage": "T-Broiler", "location": "T-Grow Side A - _TC",
    "age_days": 28, "week": 5, "alive": 98, "deaths": 2, "sold": 0,
    "cost_to_date": 80.0, "cost_per_bird": 0.82, "revenue": 0.0, "profit": -80.0,
    "move_due": false
  },
  "in_period": {"deaths": 2, "sold": 0, "revenue": 0.0, "inputs_bought": 0.0}
}
```

`posting_date` may not be in the future. `side` is required when `next_role` is set and must be one
of `free_sides`; it must be omitted for the move to selling.

### 3.11 Prices and `bird_prices` / `set_bird_price`

Prices use the price lists awesome_dashboard uses: the buying list set in Buying Settings and the
selling list set in Selling Settings, or ERPNext's Standard Buying and Standard Selling when those
are empty. A price is the list's general Item Price for the item (no customer or supplier).

```
GET frappe_livestock.api.dashboard.bird_prices
  company
```

The selling price of each bird the company sells: each of its templates' final stage item, which
the till sells from the selling warehouse. One price covers every batch of that template.

```json
{
  "price_list": "Standard Selling",
  "currency": "USD",
  "birds": [
    {"template": "T-Broiler", "item_code": "T-Broiler", "item_name": "T-Broiler", "rate": 6.0}
  ]
}
```

`rate` is `null` for a bird with no price yet.

```
POST frappe_livestock.api.dashboard.set_bird_price
  company, item_code, rate
```

Sets the bird's selling price and returns its `birds` row. `rate` must be more than 0. Setting the
same price again changes nothing, so it takes no `key`. The till's POS Profile must use the same
selling price list for the price to show at the till.

### 3.12 Retries

Every write except `cancel_livestock_purchase` and `set_bird_price` takes a `key` (the caller's id for that action,
1–100 characters). Store it on the action, not the form: a retry with the same key returns the
first call's result and writes nothing. Reusing a key for a different batch or action is refused.
The repeat call returns exactly the first response — for `log_deaths` the example above, unchanged,
even though no second death was recorded.

### 3.13 Errors

Frappe returns HTTP 417 for a validation error and 403 for a permission error. The response's
`exc_type`/message carries the text below. Show it to the user; the messages are written for them.

| Called | Condition | Message |
| --- | --- | --- |
| the three period reads | `from_date > to_date` | `From date 2026-12-05 is after to date 2026-12-01` |
| the three period reads | date not `YYYY-MM-DD` | `From date must be a date written as YYYY-MM-DD, not 01-12-2026` |
| `farm_overview` | bad `grouping` | `Grouping must be one of day, week, month, quarter, not year` |
| `batch_detail` | not a livestock batch | `NOPE is not a livestock batch` |
| the three period reads and purchase lookups | no Company read | `Not permitted` (403) |
| `log_deaths` | not a whole number | `Deaths must be a whole number` |
| `log_deaths` | zero | `Deaths must be more than 0` |
| `log_deaths` | future date | `Deaths cannot be logged for a future date` |
| `log_deaths` | more than alive | `Only 487 birds are alive in batch T-BRL-2026-11-05` |
| `log_deaths` | closed week's date | `Week 4 is already closed` |
| `log_deaths` | inactive batch | `Batch T-BRL-2026-11-05 is not active` |
| `confirm_move` | no move due | `No move is due for batch T-BRL-2026-11-07` |
| `confirm_move` | side missing | `Choose a side of T-Grow House for batch T-BRL-2026-11-07` |
| `confirm_move` | side taken | `T-Grow Side A - _TC is not a free side of T-Grow House` |
| `confirm_move` | side given for the move to selling | `The move to selling takes no side` |
| `confirm_move` | future date | `A stage move cannot be booked for a future date` |
| `create_livestock_purchase` | non-livestock item | `_Test Item is not a livestock item: use a general purchase for _Test Item` |
| `create_livestock_purchase` | future invoice date | `The invoice date 2027-01-01 is in the future` |
| `create_livestock_purchase` | two chick rows | `A livestock purchase can have only one chick row: it starts one batch` |
| `create_livestock_purchase` | input row, no batch, no chicks | `Row 1: T-Feed needs a batch (or chicks on this purchase to start one)` |
| `create_livestock_purchase` | input row naming a batch, alongside chicks | `Row 2: T-Feed goes to the new batch these chicks start: leave its batch empty` |
| chick purchase | no free side | `No free slot in house role T-Brooder` |
| `cancel_livestock_purchase` / `amend_livestock_purchase` | general purchase | `ACC-PINV-2026-00006: this is a general purchase` |
| `cancel_livestock_purchase` / `amend_livestock_purchase` | not submitted | `Purchase Invoice ACC-PINV-2026-00006 is not submitted` |
| `set_bird_price` | not one of the company's birds | `T-Feed is not a bird Njeremoto Enterprises sells` |
| `set_bird_price` | 0, negative or not a number | `The price for T-Broiler must be a number more than 0` |
| keyed writes | key reused differently | `Request key doc-log-deaths-1 was already used for a different request` |
| keyed writes | key missing/too long | `A request key of 1 to 100 characters is required` |

For a write refused by permissions, show ERPNext's `Not permitted` message.

---

## 4. Date rules

The global filter period maps directly to the arguments:

| Global filter | Arguments |
| --- | --- |
| The selected period | `from_date`, `to_date` |
| The period before it (trend arrows) | `prev_from_date`, `prev_to_date` |
| Chart grouping | `grouping` |

`to_date` may be in the future for "this week" or "this month".

The three period reads (`farm_overview`, `batches_in_period`, `batch_detail`) have:

```json
"period": {"from_date": "2026-11-01", "to_date": "2026-11-30", "as_of": "2026-11-30", "is_past": true}
```

- `as_of = min(to_date, today)`. Snapshots are as of that date.
- `ended_on` is `null` when the batch ended after `period.as_of`: it is snapshot-relative. Use today's
  call to learn the real end date.
- `is_past = as_of < today`. A period is past only when its end is before today.
- **Period figures** count what happened inside `from_date..to_date`: the charts, `in_period`,
  `placed`, `deaths`, `mortality_pct`, `sold`, `revenue`, `inputs_bought`, `profit_completed`.
- **Snapshot figures** are as of `as_of`: `alive`, `active_batches`, `sides_occupied`, `housing`,
  and every `batch.as_of` block.
- For a range ending in the future, snapshots stop at today and period flows still use `to_date`.

**`null` means "show –", never zero.** A zero is a real measured zero. These are `null`:

| Field | `null` when |
| --- | --- |
| `cards.<name>.prev` | no previous range was passed |
| `cards.profit_completed.prev` | always, even with a previous range |
| `cards.moves_due` | the period is past |
| `batch.as_of.move_due` | the period is past |
| `weeks[].tasks_done` | the period is past |
| `housing[].sides[].resting_days` | the period is past, the side is occupied, or it has never been emptied |
| `move_preview` | no move is due |
| `move_preview.next_role` / `suggested_side` | the move is to selling / no side is free |
| a purchase's `batch` | an input-only purchase started no batch |

Charts are zero-filled up to `as_of`, so a quiet bucket is `0`, not `null`; a future bucket is absent.

---

## 5. Suggested mapping to existing components

Suggestions, not layout decisions.

| Component | Fields |
| --- | --- |
| `NumberCard` + `prev` | `cards.placed`, `deaths`, `mortality_pct`, `sold`, `revenue`, `inputs_bought`, `alive`, `active_batches`, `moves_due`. `sides_occupied` can show `value`/`total`. |
| `NumberCard` without `prev` | `profit_completed` (its `prev` is always `null`). |
| Bar chart | `charts.deaths` (`value`), `charts.inputs` (`amount`). |
| Line or bar chart | `charts.sold` (`qty`, optionally `revenue` on a second axis), `charts.alive` (`value`). |
| Batches table | `batches_in_period.batches`, one row per batch, using `as_of` and `in_period`. |
| Housing table | `farm_overview.housing`, one row per side. |
| Week table | `batch_detail.weeks`. |
| Where-it-lived timeline | `batch_detail.stays`. |
| Daily chart or table | `batch_detail.daily`. |
| Purchase item picker | `livestock_purchase_items`. |
| Purchase batch picker | `purchase_batches`. |
| Bird prices dialog | `bird_prices`, saving each change with `set_bird_price`. |

The `period` block labels the page; `is_past` decides whether to hide the live-only buttons.

---

## 6. Access

Reads need read permission on the **Company** and the **Project** (the batch). Batches are listed
through ERPNext permissions, so User Permissions and sharing apply:

- A user without Company read gets `Not permitted` (403).
- A user without Project read gets no batches from `batches_in_period` (an empty list); housing
  still shows an occupied side but with `batch: null`.
- `batch_detail` checks read on that one Project.

Writes go beyond read access:

| Method | Besides the dashboard role |
| --- | --- |
| `log_deaths` | Manufacturing User, Manufacturing Manager, Stock User or System Manager; write on the Project |
| `move_preview`, `confirm_move` | Manufacturing User, Stock Manager or System Manager; write on the Project |
| `bird_prices`, `set_bird_price` | Sales Manager, Sales Master Manager or System Manager; read on the Company |
| purchase methods | **Purchase Manager, Stock User, Accounts User and Projects User — plus Manufacturing User for chick purchases and for cancel/amend.** System Manager alone is not enough: the endpoint refuses up front and names the missing roles. |

**The Awesome Dashboard User role covers everything on its own**: it is enough for every read and
every write above. The dashboard's read-only reporting user cannot call any write. Writes go through
the operations user, which only Admins get: show the Log deaths and Move buttons to Admins only, and
show `Not permitted` if a call is refused anyway.

---

## 7. Trying it out

### Put a demo farm on a site

```bash
bench --site <site> execute frappe_livestock.tests.factories.demo_batch
```

It commits and seeds a Selling batch `T-BRL-2026-10-01` and a Growing batch `T-BRL-2026-11-05` with
its move due. The demo company and supplier are `_Test Company` and `T-Supplier` on a test site.
`clear_demo_batch` exists to remove it again.

**Known issue:** `clear_demo_batch` is currently broken — it crashes with `LinkExistsError` while
removing linked documents, so a reader following this section today hits the crash. The fallback is
to rebuild the demo data surgically or re-run the seeding on a fresh site.

On a dev site you can also call any method without HTTP:

```bash
bench --site <site> execute frappe_livestock.api.dashboard.farm_overview \
  --kwargs '{"company":"_Test Company","from_date":"2026-11-01","to_date":"2026-12-05","grouping":"week"}'
```

### With an API token

Create a token (User → API Access) and send it in the `Authorization` header. Reads take query
arguments:

```bash
curl -s -H "Authorization: token <key>:<secret>" \
  "https://<site>/api/method/frappe_livestock.api.dashboard.farm_overview?company=_Test%20Company&from_date=2026-11-01&to_date=2026-12-05&grouping=week"
```

```bash
curl -s -H "Authorization: token <key>:<secret>" \
  "https://<site>/api/method/frappe_livestock.api.dashboard.batch_detail?batch=T-BRL-2026-11-05&from_date=2026-11-01&to_date=2026-11-30"
```

Writes are `POST` with a JSON body:

```bash
curl -s -H "Authorization: token <key>:<secret>" -H "Content-Type: application/json" \
  -X POST "https://<site>/api/method/frappe_livestock.api.dashboard.log_deaths" \
  -d '{"batch":"T-BRL-2026-11-05","qty":1,"key":"my-action-1","reason":"weak on arrival"}'
```

```bash
curl -s -H "Authorization: token <key>:<secret>" -H "Content-Type: application/json" \
  -X POST "https://<site>/api/method/frappe_livestock.api.purchase.create_livestock_purchase" \
  -d '{"company":"_Test Company","supplier":"T-Supplier","key":"my-purchase-1",
       "invoice_number":"INV-1","invoice_date":"2026-12-05",
       "items":[{"item_code":"T-Day-Old Chick","qty":50,"rate":1.0}]}'
```

`items` may also be sent as a JSON string. The response is the same JSON shown in §3.

---

## 8. What isn't available, and why

- **Weights and feed conversion.** Not in this phase. No method returns weights, average daily gain
  or feed-conversion ratio; do not build those cards yet.
- **Other writes from the dashboard.** Task ticks, template or house changes, sales and sell-out stay
  on the desk. The dashboard exposes only deaths, moves and livestock purchases.
- **Task ticks for past dates.** `weeks[].tasks_done` is `null` for a past period because the data is
  kept for the current view, not snapshotted per date.
- **Resting days for past dates.** `housing[].sides[].resting_days` is `null` for a past period
  because occupancy is rebuilt, but "days since emptied" is only meaningful as of today.
