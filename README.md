### Frappe Livestock

Runs livestock batches (e.g. broilers) on standard ERPNext documents. A batch is a Project; each
stage is a Work Order; each week is a Job Card; deaths are the Work Order's process loss; sales are
ordinary POS or Sales Invoices. The app only creates and links those documents. ERPNext stays the
ledger, so stock, valuation, project costing and the Gross Profit report work as usual.

**New here? Read the [user guide](docs/user-guide.md)**: setup and daily use, with screenshots.

Building the dashboard livestock pages? Read the [dashboard hand-over](docs/dashboard-handover.md):
the API contract for the erpnext-dashboard pages.

### Installation

Targets **Frappe v16 and ERPNext v16** (ERPNext is installed as a `required_apps` dependency).

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch version-16
bench install-app frappe_livestock
bench --site $SITE migrate
```

### Setup (once)

1. **House roles.** Create a *Livestock House Role* per kind of house, e.g. `Brooder`,
   `Grow House`.
2. **Houses and slots.** A house is a group Warehouse with its *Livestock House Role* set. Each
   slot is a child Warehouse under it, holding one batch at a time. Add more slots or houses any
   time. Every slot gets a Workstation of the same name automatically.
3. **Items.**
   - One stock Item per stage, plus the stocking item, all with *Has Batch No* (e.g.
     `Day-Old Chick` → `Broiler Grower` → `Broiler`).
   - Feed and medicine Items, grouped into Item Groups (e.g. `Feed`, `Medicine`).
4. **Livestock Template**, one per species or production type:
   - *Batch Prefix* (batch codes are `{prefix}-{placement date}`, e.g. `BRL-2026-12-01`);
   - *Stocking Item* (the item whose receipt starts a batch);
   - *Selling Warehouse* (where finished birds go to be sold);
   - *Input Item Groups* (feed, medicine: anything bought against a batch and consumed into it);
   - *Stages*, in order: stage item, from item, start and end week, house role;
   - *Week Tasks*: the checklist for each week (e.g. week 2: vaccinate Gumboro).

   Saving the template generates one Operation per week and one BOM per stage, and keeps them in
   sync when you edit it.
5. **Livestock Settings**: company and *Stage Reminder Days* (how long after the expected date a
   move reminder turns "Overdue").

   Installing or migrating the app also switches on *Accounts Settings → Enable Accounting
   Dimensions*: ERPNext hides the purchase rows' *Project* field (where you pick the batch) until
   it is on. Leave it on.
6. **POS.** Set the POS Profile's warehouse to the template's *Selling Warehouse*.

### Daily use

- **Buy chicks** with a normal Purchase Receipt of the stocking item. On submit the batch is born:
  a Project and Batch named after the placement date, the birds received into the rested-longest
  free slot of the first stage's house, a Production Plan with one Work Order per stage, and the
  first stage started with its week Job Cards.
- **Buy feed and medicine** on Purchase Orders, Receipts or Invoices. Pick the batch in each
  row's *Project* field, which lists only active batches for feed and medicine items. With one
  active batch it is filled in on save. The stock is received into that batch's current slot (or
  the selling warehouse once it is selling).
- **Each week**, open the week's card from the Project (or the Livestock workspace): tick the
  checklist, log deaths, attach photos. Elapsed weeks close themselves overnight.
- **Log deaths** with *Log mortality* on the Project. While growing they go on the week's card;
  while selling they are booked as a Material Issue.
- **Move a batch** when it is due: you get a notification, and the Project shows *Move to …* (or
  *Move to selling* for the last stage). Confirm the date and slot. Nothing moves until you
  confirm.
- **Sell** at the POS or on a Sales Invoice with update stock. The oldest batch is picked first
  when no batch is chosen.

The *Livestock* workspace shows active batches, birds alive, moves due and a housing view
(each slot's occupant, or how long it has rested).

### What the app does for you

- On chick receipt: creates the Project, batches, Production Plan, Work Orders and week Job Cards.
- Routes feed and medicine to the chosen batch's slot and stamps the row's project.
- Closes each elapsed week card, writing one time log for the whole week (no timers). A stage's
  last card stays open until you confirm the move.
- Reminds Manufacturing Users when a move is due, and again as "Overdue" after the set days.
- On a confirmed move: closes the stage's cards, consumes the feed and medicine sitting in the
  slot into the stage's cost, converts the birds with process loss equal to the deaths logged in
  that stage, moves them to a free slot of the next house (or to the selling warehouse), frees the
  old slot and starts the next stage. On the move to selling, the last slot stays the batch's
  until it sells out.
- On every sale: stamps each invoice row's project from its batch, so revenue lands on the batch.
- When the last bird is sold or dies: writes off feed bought while selling to the batch, marks the
  Project Completed and frees the slot.
- Shows per-batch numbers on the Project: age, week, stage, location, alive, deaths, cost to date,
  cost per bird, revenue and profit.

Loss on a batch only ever comes from logged deaths.

### Notes

- **Capacity planning is switched off** in Manufacturing Settings on every migrate. This is
  required: with it on, ERPNext's capacity planning rejects the week-long operations the week
  Job Cards are built from.
- Slot Workstations have a production capacity of 2, so a batch leaving a slot and the next one
  arriving can overlap on the handover day.
- Moves need the Manufacturing User, Stock Manager or System Manager role. Everyone using the app
  also needs Projects User, since batches are Projects.

### Tests

Run on a dedicated test site:

```bash
bench --site livestock_test.localhost run-tests --app frappe_livestock
```

`tests/test_lifecycle.py` walks one broiler batch from chick receipt to sell-out.

### Contributing

This app uses `pre-commit` (ruff, eslint, prettier, pyupgrade):

```bash
cd apps/frappe_livestock
pre-commit install
```

### License

mit
