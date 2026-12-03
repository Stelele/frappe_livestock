# Frappe Livestock (rewrite) — ERPNext-native Design

- **App:** `frappe_livestock` (Frappe / ERPNext v16), full rewrite from scratch
- **Date:** 2026-12-01
- **Status:** builder-checked; awaiting owner approval
- **Supersedes:** `2026-10-28-livestock-orchestrator-design.md` (and all code built from it)

---

## 1. Intent (the why)

The owner raises livestock (broilers first; pigs, goats, cattle, fish later) and wants to know what
each batch costs, what dies, and what profit it makes.

The previous implementation built its own primitives (custom Batch, Mortality, Feed Event, Housing,
Batch Cost doctypes) **beside** ERPNext. That lost the benefits of ERPNext's battle-tested
Projects, Manufacturing and Stock modules, and the owner never installed it.

The rewrite treats a batch as what it really is: **manufacturing of biological assets**, tracked on a
**Project**. It uses ERPNext's own documents end to end: Purchase cycle, Project, Batch No,
Production Plan, BOM, Work Order, Job Card, Stock Entry, POS. It adds only an **orchestration layer**
that removes the manual paperwork that made those modules painful the first time:

- having to remember to select the project on every document,
- setting up production plans / BOMs / work orders by hand for every batch,
- job card timers running for weeks,
- forgetting to untick process loss on stage conversions, so the project showed "conversion loss"
  for birds that were still alive, blurring real mortality.

**The owner configures once; the app does the paperwork; the owner only confirms things that
physically happened.**

---

## 2. Goals · Non-goals · Anti-goals

| | |
|---|---|
| **Goal** | Every batch is a real ERPNext Project collecting all its costs (chicks, feed bought in bursts, medicine) and its revenue. |
| **Goal** | Stages are real Items (Day-Old Chick → Broiler Grower → Broiler) converted by real Work Orders, with feed cost flowing into the bird's stock valuation automatically. |
| **Goal** | Loss on a batch is **only** real mortality: never conversion/process loss the owner didn't cause. |
| **Goal** | Weekly Job Cards act as checklist + diary + photo/video timeline + mortality log, with no timers. |
| **Goal** | Housing (houses, slots, which stage uses which) is configuration; "last used" / "rested since" is derived, never typed. |
| **Goal** | Species-generic: a new species is a new template, not new code. |
| **Goal** | Profit per batch visible through standard ERPNext reports (Project Profitability, Gross Profit by batch). |
| **Non-goal** | Tracking feed consumption (bag opened/finished, days a bag lasted). Owner records *buying* feed only. |
| **Non-goal** | Per-animal identity (tags/serials), weight tracking, vaccine reminders beyond the weekly checklist: later phases. |
| **Non-goal** | Slaughter / dressed products. Broilers are sold live. |
| **Anti-goal** | Custom doctypes that duplicate an ERPNext concept (own batch ledger, own housing ledger, own cost ledger). |
| **Anti-goal** | Any step where the owner must re-select or re-type something the system knows (project, batch, slot, week, process loss). |
| **Anti-goal** | Timers, or any document that silently stays "in progress" because nobody closed it. |
| **Anti-goal** | The app guessing at a physical event (a move, a stage change) and booking it without confirmation. |

---

## 3. Constraints

1. Frappe/ERPNext v16 app layout. Whitelisted methods live under `frappe_livestock/api/…`.
2. ERPNext stays the ledger. The app writes only standard ERPNext documents (plus a few small config
   doctypes and custom fields). No parallel stock or cost bookkeeping.
3. Low volume (a few batches at a time, monthly placements): simple synchronous code, no queues.
4. Generic: species, stage items, durations, checklists, houses are configuration, never hardcoded.
5. The previous app was never installed anywhere, so there's no data migration. Old doctypes and code
   are deleted.

---

## 4. Approaches considered

| # | Approach | Trade-off | Outcome |
|---|---|---|---|
| 1 | **Fully automatic by calendar:** daily job converts stages on the template's day | Zero taps, but real moves vary (6 vs 7 weeks, day 28 vs 30). Books and house "last used" drift from reality | Rejected |
| 2 | **Automatic paperwork, one-tap confirm for physical events:** all docs pre-created from template; stage changes prepared on schedule, owner confirms (or edits the date); weekly cards self-close | Two taps per batch (→ grower, → broiler) | **Chosen by owner** |
| 3 | As 2, but **one Work Order per batch** using v16 semi-finished-goods tracking | Cleaner single WO, but newer, less battle-tested ERPNext feature: against the reason for the rewrite | Rejected |

Also decided: **feed cost flows into bird valuation (option "B")**. Feed/medicine are stock items
bought against the batch's project and automatically consumed into the stage Work Orders, so the
Broiler's valuation is its true cost and ERPNext Gross Profit shows real margin. Owner condition:
**"as long as I never have to touch it."**

---

## 5. Domain mapping (real life → ERPNext)

| Real life | ERPNext document | Who creates it |
|---|---|---|
| A batch of birds | **Project** + **Batch No** (on all bird items, linked to the Project) | App, on chick receipt |
| Buying chicks / feed / medicine | Purchase Order → Purchase Receipt → Purchase Invoice → Payment Entry | Owner (standard flow), app fills project/batch |
| Stage items | **Item**s: `Day-Old Chick`, `Broiler Grower`, `Broiler` (batch-tracked, stock items) | Owner, once (template) |
| Stage conversion recipe | **BOM** per stage (1 × previous stage item + feed/medicine rows), with operations = weeks | App, generated from template |
| The batch's production schedule | **Production Plan** (one per batch, linked to Project) | App |
| A stage | **Work Order** (one per stage, project + batch set) | App, via Production Plan |
| A week | **Job Card** (one per week-operation) | ERPNext, from Work Order |
| Weekly jobs | **Sub-operations** on the week's Operation → checklist on the Job Card | Owner, once (template) |
| Diary / photos / videos | Job Card remarks + attachments | Owner, as they go |
| A house and its slots | **Warehouse** group (house) + child Warehouses (slots) | Owner, once (config) |
| Birds moving houses / changing stage | Work Order Material Transfer + Manufacture Stock Entries | App, on owner's one-tap confirm |
| Deaths | **Mortality Log** row on the week's Job Card → becomes Work Order process loss at stage end | Owner logs; app books |
| Selling a live bird | POS Invoice / Sales Invoice of `Broiler`, batch picked FIFO | Shop (standard POS); app stamps project |

---

## 6. Configuration (done once)

### 6.1 Livestock Template (custom doctype, one per species/production type)

```
Livestock Template: "Broiler"
  stocking_item:     Day-Old Chick
  batch naming:      BRL-{YYYY}-{MM}-{DD}         (placement date)
  stages (child, ordered):
    | stage item       | from item      | weeks | house role | weekly checklist (per week)         |
    | Broiler Grower   | Day-Old Chick  | 1–4   | Brooder    | wk1: …, wk2: vaccinate Gumboro, …   |
    | Broiler          | Broiler Grower | 5–7   | Grow House | wk5: …                              |
  input item groups consumed into stages: Feed, Medicine   (anything bought against the project)
```

- `weeks` gives the *expected* stage length. The final stage's length is a target, not a deadline
  (6 or 7 weeks); the owner confirms when birds are ready for sale.
- On save, the app generates and keeps in sync: one **Operation** per week (named e.g.
  `Broiler W02`) with the checklist as **sub-operations**, and one **BOM** per stage
  (`with_operations` = 1, routing = that stage's week operations, `process_loss_percentage` = 0, raw
  material = 1 × from-item). Feed/medicine are *not* BOM lines: they're added to each Work Order's
  consumption at stage close from what was actually bought (see §7.4).

### 6.2 Housing (config on Warehouse via custom fields)

- A **house** = group Warehouse with custom field `livestock_house_role` (e.g. Brooder, Grow House).
- A **slot** = child Warehouse under it. One batch per slot. Owner adds houses/slots freely
  (expansion = add warehouses).
- **Derived, not typed** (from Stock Ledger on the slot): `occupied_by` (batch), `last_emptied_on`,
  `rested_days`. Shown on a small housing view.
- Slot choice: the free slot in the right house role that has rested longest. The owner can override
  on the confirm dialog.

### 6.3 Livestock Settings (single)

Company, WIP behaviour, days-overdue before nagging. The roles allowed to use the app and to confirm moves are fixed in code, not settings.

---

## 7. Orchestration rules

### 7.1 Chick receipt → batch is born
`Purchase Receipt.on_submit`, for an item that is a template's `stocking_item`:
1. Create **Project** `BRL-2026-12-01` (from template naming, placement = posting date).
2. Create **Batch No** of the same name; set it on the receipt row's batch bundle. *(Batch must
   exist before PR stock posting: done in `before_submit`/`validate`.)*
3. Set the receipt row's project and warehouse = chosen brooder slot.
4. Create the **Production Plan** (project set) for all stages → **Work Orders** per stage (project,
   batch, source/target warehouses = slot) in Draft/Not Started, planned start dates from the
   template weeks.
5. Start the first stage's Work Order: material transfer of chicks into it, which creates the week
   Job Cards with expected week dates.

### 7.2 Purchases of feed / medicine → land on the right project
- **Owner decision:** the owner picks which batch each feed/medicine purchase row belongs to. On
  Purchase Order / Receipt / Invoice rows for input-group items, a **Livestock Batch** picker (active
  batches only, shown as "BRL-2026-12-01 · wk3 · Brooder A") sets the row's `project` and
  receives the stock into that batch's current slot warehouse. If only one batch is active it is
  prefilled. To split a burst between batches, use one row per batch.
- Stage close (§7.4) consumes the feed/medicine sitting in the batch's own slot warehouse, so there's
  no cross-batch apportioning logic.
- The Purchase Invoice / Payment Entry stay standard. The project's costing comes from ERPNext's own
  project costing.

### 7.3 Weekly Job Cards: no timers
- Owner ticks sub-operations, writes remarks, attaches photos/videos, logs mortality (child table
  **Mortality Log** on Job Card: qty, reason, date).
- When the week's end date passes (daily scheduler), or when the owner closes it early, the app
  writes **one time log covering the week** (start → end, completed qty = live birds) and submits
  the card. Unticked checklist items stay visible on the submitted card as "skipped". Submitting
  never blocks on them.
- No time tracking anywhere. Workstation/hour rates are zero.

### 7.4 Stage change: prepared automatically, confirmed with one tap
When a stage's last week is reached, a **"Move BRL-2026-12-01 to Grow House?"** prompt appears
(workspace card + notification). On **Confirm** (date defaults to today, editable; slot prefilled):
1. Close any open week Job Cards (as 7.3).
2. Add feed/medicine bought against the project since the last stage close as **consumed items** on
   the Work Order's Manufacture entry (whatever is in the project's input warehouse, at valuation).
3. Manufacture stock entry: consume N `from-item`, produce (N − deaths this stage) `stage item`,
   with `process_loss_qty` **= deaths logged in this stage, exactly** (0 if none), batch preserved,
   target = new slot.
4. Start the next stage's Work Order (transfer into it, Job Cards created).

Final stage (→ Broiler): same, output lands in the sales warehouse/slot; the batch status becomes
**Selling**. **Owner decision:** feed/medicine bought for a batch while it is Selling is charged to
the batch's Project: at sell-out (or on each later stage-less purchase, builder's choice) it is
issued via Material Issue stock entry against the project. Batch profit stays exact; per-sale Gross
Profit slightly flatters the last sales (accepted). If the owner doesn't confirm within N days of the expected date, they get a reminder.
The app never auto-books.

### 7.5 Mortality → the only loss
- Logged on the current week's Job Card (quick dialog from the batch view or phone).
- Live: the project view shows birds alive, deaths, and estimated loss (deaths × current cost/bird).
- Booked: at stage close, as that Work Order's process loss (7.4 step 3), so the dead birds' cost is
  absorbed by the survivors. Mortality during the final **Selling** phase is booked as a Material
  Issue stock entry against the project (no Work Order is open then).

### 7.6 Sales: live birds at the shop
- Standard POS / Sales Invoice of `Broiler`, batch-tracked, FIFO picks the oldest batch.
- On submit, the app stamps each item row's `project` from its batch (so revenue lands on the batch's
  Project).
- When a batch's Broiler stock reaches 0, the Project is marked Completed and the slot becomes free.

### 7.7 What the owner sees
- **Batch view** (Project form additions or a small page): age/week, stage, house/slot, alive,
  deaths, cost to date, cost per bird, revenue, profit, weekly cards with photos.
- **Housing view:** each slot: occupied by / resting since.
- Standard reports for everything else.

### 7.8 UI principles (owner: the old UI is "atrocious… use it as a template of what not to do")

**What the old app did (don't repeat):** hand-built desk pages (`batch_dashboard.js`,
`purchase_entry.js`) that string-concatenated jQuery HTML, stacked `FieldGroup`s into fake tables,
rebuilt forms ERPNext already has (a parallel purchase screen), shipped no styling, and buried logic
under defensive fallbacks (`money()`/`rel()` wrappers). The result looked and felt bolted on.

**Rules for the rewrite:**
1. **Native first.** Use ERPNext's own surfaces wherever one exists: a **Livestock Workspace**
   (shortcuts, Number Cards, Dashboard Charts), Project form **connections/dashboard**, list view
   indicators, standard reports, the standard Purchase flow. No parallel screens for things ERPNext
   already has a form for.
2. **Custom UI only where nothing native fits:** the stage-change confirm dialog, the mortality
   quick-entry dialog, the batch overview and the housing view. Each one is small and single-purpose.
3. **Custom views are real components, not string-built HTML.** Use Frappe's built-in UI primitives
   (`frappe.ui.Dialog`, form `dashboard` sections, `frappe.render_template` with Jinja-style
   templates in `.html` files) and one small app stylesheet built on Frappe's CSS variables, so it
   matches the desk in light and dark mode.
4. **Phone-first for capture:** mortality entry and week-card ticking must be one screen, big tap
   targets, no horizontal scrolling at 360px.
5. **Visual bar:** every custom view gets a screenshot review (desktop + 360px, light + dark) before
   it's called done.

---

## 8. Custom footprint (everything the app adds)

| Kind | Name |
|---|---|
| DocType | Livestock Template (+ child: Livestock Template Stage, Livestock Template Week Task) |
| DocType | Livestock Settings (single) |
| Child DocType | Mortality Log (on Job Card) |
| Custom Fields | Warehouse: `livestock_house_role`; Project: `livestock_template`, `livestock_batch`, `placement_date`, `livestock_status`; Job Card: `mortality_log` |
| Hooks | Purchase Receipt (validate/submit), Purchase Order/Invoice (project fill), POS/Sales Invoice (project stamp), Job Card (time-log fill), Livestock Template (generate Operations/BOMs) |
| Scheduler | daily: close elapsed week cards, raise stage-change prompts / reminders, complete sold-out batches |
| UI | stage-change confirm dialog, mortality quick entry, batch view, housing view |

---

## 9. Phases

| Phase | Scope |
|---|---|
| **1** | Everything in §6–§8 for broilers. |
| **2** | Second species via template (proves genericity); weights; vaccine schedule reminders. |
| **3** | Forecasting (feed needs, house availability calendar), richer dashboards. |

---

## 10. Owner decisions (verbatim intent)

1. Use ERPNext's own Purchase, Project, Manufacturing (Production Plan, BOM, Work Order, Job Card) and Stock, not custom primitives.
2. Chick receipt automatically creates the batch's Project.
3. Feed is bought in bursts. Record buying, not consumption.
4. Stages are distinct items (Day-Old Chick → Broiler Grower ~wk4 → Broiler ~wk6–7). Only Broiler is sellable.
5. Feed cost flows into bird valuation (B), "as long as I never have to touch it".
6. Process loss = real mortality only; conversion is never loss.
7. Job Cards: weekly checklist, no timers, mortality + diary + photos/videos.
8. Two houses (brooder; grow house after wk4), two batches each. Housing fully configurable for expansion.
9. Sold live at the shop.
10. Approach 2: automatic paperwork, one-tap confirmation of physical events.
11. The UI of the old app is the template of what not to do (see §7.8).
12. The owner picks which batch each feed/medicine purchase is assigned to.
13. Feed bought during the Selling phase is a project expense (Material Issue), not folded into bird valuation.

## 11. Calls made by Claude (check these)

1. Batch = Project **and** Batch No (same name). Batch No keeps concurrent batches apart in stock and makes POS FIFO + revenue attribution automatic.
2. Weeks = Operations; checklist = sub-operations; one BOM per stage generated from the template.
3. Feed/medicine are consumed into the stage Work Order at stage close, not as BOM lines (quantities aren't known up front). Feed bought late in a stage is charged to that stage (accepted simplification).
4. Mortality logged on the Job Card, booked as exact process loss at stage close. Final-stage deaths booked as Material Issue.
5. Houses = group Warehouses, slots = child Warehouses; "last used" derived from the Stock Ledger.
6. Week cards auto-close on their end date with a synthetic whole-week time log.
7. Stage-change prompts nag after N days and never auto-book.
8. The old code is deleted entirely; no migration.

## 12. Builder-check findings (verified against ERPNext v16 source) and how the design handles them

| Finding | Resolution (Claude's call unless marked) |
|---|---|
| A Batch ID is unique and belongs to one item (`stock/doctype/batch/batch.json`, `batch.py:124`) | One Batch per stage item: `BRL-2026-12-01-DOC`, `-GRW`, `-BRL`; each has custom field `livestock_project` → Project. "Batch preserved" in §7.4 means "the next stage item gets the next batch of the same family". |
| Job Card submit requires completed + process loss = for_quantity; with sub-operations, every sub-op needs time logs (`job_card.py:536`, `857–907`, `1131–1147`) | **Checklist does not use sub-operations.** Job Card gets a custom child table **Week Task** (task, done ✓, note) copied from the template week. Unticked tasks never block submit. One Operation per week only. |
| Mortality must sit on the weekly card as `process_loss_qty` for the quantities to balance; Manufacture pulls process loss from Job Cards (`stock_entry.py:3986`, `4055`) | Deaths logged in a week's Mortality Log set that card's `process_loss_qty`; completed qty = birds in − deaths. Stage process loss then equals real deaths by construction, which fulfils owner decision 6. |
| Time-log overlap check throws across concurrent cards (`job_card.py:467–478`, `573`, `653`) | Each **slot is also a Workstation** (created with the slot warehouse). A batch's Work Order uses its slot's workstation, so concurrent batches never overlap. |
| Job Cards are created on Work Order submit; capacity planning errors on multi-week ops (`work_order.py:1167`, `1479`) | App setup turns off capacity planning (Manufacturing Settings `disable_capacity_planning`). Work Orders for later stages stay Draft until the previous stage is confirmed. |
| Project costing ignores purchases of stock items (`projects/doctype/project/costing/queries.py:50–61`) | Batch "cost to date" / cost per bird is calculated by the app (purchases against the project + allocated feed). Sale rows get `project` stamped in **validate** (before stock ledger), not on submit. |
| Can one batch span slots / split moves? | No: one batch = one slot, and the whole batch moves on confirm (owner: two batches per house). |
| Manufacture entry can consume non-BOM items (`stock_entry.py:1816–1851`) | Confirmed. §7.4 step 2 works. |
