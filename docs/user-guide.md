# Frappe Livestock: user guide

This guide walks through running broiler batches with Frappe Livestock, from setting up the farm
to selling the last bird. The screenshots come from a demo farm, *Sunrise Poultry*, with one
brooder house and one grow house of two sides each.

Each batch is made of ordinary ERPNext documents: a **Project** for the batch, a **Work Order**
for each stage, a **Job Card** for each week, and **Purchase Receipts** and **Sales Invoices** for
buying and selling. You never create the Project, Work Orders or Job Cards yourself. The app does
that when the chicks arrive, and you confirm the physical events (deaths, moving the birds).

- [1. One-time setup](#1-one-time-setup)
- [2. Receiving chicks starts a batch](#2-receiving-chicks-starts-a-batch)
- [3. Buying feed and medicine](#3-buying-feed-and-medicine)
- [4. Every week: the week card](#4-every-week-the-week-card)
- [5. The batch at a glance](#5-the-batch-at-a-glance)
- [6. Moving birds to the next house](#6-moving-birds-to-the-next-house)
- [7. Selling](#7-selling)
- [8. The Livestock workspace and Housing](#8-the-livestock-workspace-and-housing)
- [Who can do what](#who-can-do-what)
- [Questions](#questions)

---

## 1. One-time setup

Do these steps once, in this order. Expanding later (another house, another side) only means
repeating step 1.2.

### 1.1 House roles

A *house role* is a kind of house: where the birds are at a given stage. Open
**Livestock → Livestock House Role** and create one per kind, for example `Brooder` and
`Grow House`.

### 1.2 Houses and sides (warehouses)

Houses and their sides are ordinary ERPNext Warehouses:

- A **house** is a *group* warehouse with its **Livestock House Role** set.
- Each **side** (slot) is a warehouse inside that house. A side holds one batch at a time.

![A house is a group warehouse with a Livestock House Role](images/house-warehouse.png)

Create the house first (tick *Is Group Warehouse* and pick the role), then add its sides with the
house as *Parent Warehouse*. Also create a plain warehouse for the shop, where finished birds are
sold from.

![Warehouse tree: two houses with two sides each, and the farm shop](images/warehouse-tree.png)

Each side automatically gets a Workstation of the same name. You don't need to touch it.

### 1.3 Items

Create these Items (Stock → Item):

| What | Example | Settings |
| --- | --- | --- |
| The chicks you buy | `Day-Old Chick` | Stock item, **Has Batch No** ticked |
| One item per stage the birds grow into | `Broiler Grower`, `Broiler` | Stock item, **Has Batch No** ticked |
| Feed | `Broiler Starter Crumbs 50kg`, ... | Stock item, in an Item Group such as `Feed` |
| Medicine and vaccines | `Gumboro Vaccine`, ... | Stock item, in an Item Group such as `Medicine` |

You never create batch numbers yourself: the app names them after the batch.

### 1.4 Livestock Template

A template describes one kind of production, such as broilers. Open
**Livestock → Livestock Template** and fill in:

- **Batch Prefix**: batches are named `{prefix}-{date the chicks arrived}`, for example
  `BRL-2026-11-06`.
- **Stocking Item**: the item whose arrival starts a batch (`Day-Old Chick`).
- **Selling Warehouse**: the farm shop.
- **Input Item Groups**: the item groups bought for a batch and used up by it (`Feed`, `Medicine`).
- **Stages**, in order: what the birds become, what they come from, the weeks of the stage and
  the house role they live in. The first stage starts in week 1 from the stocking item, and each
  stage starts the week after the previous one ends.
- **Week Tasks**: the checklist for each week, such as *week 3: vaccinate Gumboro*.

![The Broiler template: two stages and a checklist per week](images/template.png)

Saving the template creates the week Operations and one BOM per stage. Editing it later updates
them. Batches already growing keep the version they started with.

### 1.5 Livestock Settings

Open **Livestock → Livestock Settings**:

- **Company**: the company the farm runs under.
- **Stage Reminder Days**: how many days after a move falls due before its reminder says
  *Overdue*.

![Livestock Settings](images/settings.png)

**Accounting dimensions.** You choose which batch feed and medicine are for in each purchase
row's **Project** field.
ERPNext only shows that field while **Accounts Settings → Enable Accounting Dimensions** is
ticked, so the app ticks it when it is installed or updated. Leave it on.

### 1.6 Point of sale

If you sell at a POS, set the POS Profile's **Warehouse** to the farm shop.

---

## 2. Receiving chicks starts a batch

When the chicks arrive, make a normal **Purchase Receipt** from the hatchery with one row for
the stocking item: quantity and price. You can leave the warehouse as it is.

![A Purchase Receipt for 500 day-old chicks](images/receive-chicks.png)

You don't enter a batch number: the app creates and names the batch itself.

When you **submit** the receipt, the app:

1. creates the batch's **Project** (`BRL-2026-11-27`) and its batch number;
2. receives the chicks into the free side of the first house that has rested longest;
3. creates a **Production Plan** with one **Work Order** per stage;
4. starts the first stage and creates its week cards.

If no side is free in that house, the receipt is refused and says so. Keep one chick row per
receipt: each receipt starts one batch.

---

## 3. Buying feed and medicine

Buy feed and medicine on Purchase Orders, Receipts or Invoices as usual. For each feed or
medicine row, open the row and pick the batch in **Project**. The list shows only active
batches, with their week and where they are now:

![Picking the batch for a feed row](images/feed-pick-batch.png)

- With only one active batch, the row is filled in for you when you save, unless you sent it to
  an ordinary store warehouse.
- The feed is received into that batch's current side (or the shop, once the batch is
  selling), so it travels with the birds' costs.
- You record what you **buy**, not what the birds eat. When the birds move to their next stage,
  everything bought for them up to then is counted into their cost.

---

## 4. Every week: the week card

Each week of a batch has its own card (a Job Card). Open it from the batch's **Overview** or
from **Week Cards** in the Livestock workspace.

![Week 4 card: checklist, deaths and a photo](images/week-card.png)

On the card you can:

- **Tick the week's tasks.** Each tick saves at once; you don't press Save.
- **Log deaths** in *Livestock Mortality*: date, number and an optional reason. You can also use
  *Log mortality* on the batch (see below).
- **Add photos and videos** with *Attachments* in the side panel.
- **Write the diary** in the card's **Comments**.

![The diary in the card's comments](images/week-card-diary.png)

The card works on a phone. The tasks are large rows that are easy to tap:

<img src="images/week-card-phone.png" alt="The week card on a phone" width="320">

There are no timers to start or stop. Each night the app closes every week that has ended, and
the next week starts with the birds that were left. The last week of a stage stays open until
you confirm the move, so deaths during a late move still count against that stage.

---

## 5. The batch at a glance

Open the batch's Project. The **Overview** tab shows:

- the batch's status, week, stage and where it is;
- a reminder when a move is due or overdue;
- birds **alive**, **deaths**, **cost per bird**, and **profit** (revenue minus cost to date);
  cost per bird is the cost to date shared over the birds still alive plus those already sold, so
  deaths raise it but selling doesn't;
- every week with its status, tasks done, deaths and photos.

![The batch overview while growing](images/batch-overview.png)

**Log mortality** (top right) records deaths without opening a card. Enter how many died, the
date and a reason. While the batch is growing, the deaths go on that date's week card. While
it is selling, they are written off from the shop stock.

![Log mortality](images/log-mortality.png)

---

## 6. Moving birds to the next house

When a stage's last week ends, the batch shows **Move to Grow House** (or **Move to selling**
after the last stage), and Manufacturing Users get a reminder. Nothing moves until you confirm.

![Confirm move: what will be booked](images/move-dialog.png)

The window shows what will be booked:

- the birds moving and the deaths in this stage, which become the stage's only loss;
- the feed and medicine used up, which become part of the birds' cost;
- the date the birds moved (today or earlier, never in the future);
- the side to move into: the one rested longest is suggested, and you can pick another.

**Confirm move** books it all at once. It closes the stage's open week cards, converts the birds
to the next stage item, moves them to the new side and frees the old one. Feed bought after the
move date goes with the birds to the new side.

Moving to *selling* sends the birds to the shop. The grow-house side stays marked as theirs
until the batch sells out.

---

## 7. Selling

Sell at the POS or on a Sales Invoice with **Update Stock** ticked, as usual. You don't need to
pick a batch. The oldest batch's birds are sold first, and each invoice row is linked to its
batch so the revenue counts towards it.

The price is the final bird item's price on your selling price list (Standard Selling unless
Selling Settings names another). Set it on the Item Price as usual, or from the dashboard's
**Batches** page with **Bird prices**. One price covers every batch of that template.

![A batch while selling: birds left, sold, revenue and profit](images/batch-selling.png)

Deaths while selling are logged the same way, with **Log mortality** on the batch.

When the last bird is sold or dies, the app:

- counts any feed bought while selling as a cost of the batch;
- marks the Project **Completed**;
- frees its grow-house side, which starts resting.

POS sales are counted when the POS day is closed (at the POS Closing Entry).

---

## 8. The Livestock workspace and Housing

The **Livestock** workspace has the farm's headline numbers (active batches, birds alive, moves
due), deaths per week, and shortcuts to batches, week cards, receiving chicks and housing.

![The Livestock workspace](images/workspace.png)

**Housing** shows every house and side: which batch is in each and its status, or how many days
an empty side has rested.

![Housing](images/housing.png)

---

## Who can do what

| To | A user needs |
| --- | --- |
| See batches, tick tasks, log deaths | **Projects User**, plus Manufacturing User or Stock User |
| Confirm a move | **Manufacturing User**, Stock Manager or System Manager |
| Change templates, houses or settings | System Manager (or the roles that manage those doctypes) |
| See the dashboard livestock pages | **Awesome Dashboard User** role |
| Log deaths, confirm moves, make livestock purchases or set bird prices from the dashboard | **Awesome Dashboard User** role |

Users only see batches whose Project they are allowed to read.

## Questions

**I logged deaths on the wrong date.** While the week's card is still open, edit or remove the row
on the card. Once a week has closed, its deaths are final. Deaths you find late go in with
today's date.

**Some chicks arrived dead.** Log them as deaths on the new batch rather than returning them on the
receipt.

**A move is overdue and I'm not ready.** That's fine. The reminder says *Overdue*, the stage's
last week stays open, and deaths keep counting against the current stage until you confirm.

**I moved the birds a few days ago and forgot to confirm.** Confirm now and set the **Moved on**
date to the day they actually moved.

**Can I expand the farm?** Yes. Add a side under a house, or a new house with a role. The next
batch or move can use it straight away.
