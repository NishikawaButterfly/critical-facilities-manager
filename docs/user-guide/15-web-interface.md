# 15. The web interface

[← The audit trail](14-audit-trail.md) · [Manual index](README.md) · [Next: Common workflows →](16-common-workflows.md)

The web interface is served at `/ui/`; the service root and `/ui` redirect there.
It has three views and one header, and it is deliberately small: it shows what
the API reports, offers only the actions the API would accept, and prints the
API's refusals word for word rather than paraphrasing them.

Before reading the three sections below, know what the page as a whole does
**not** offer: no search, no filters, no forms for creating assets or orders, no
procedures, incidents, commissioning tests, punch items, evidence, or user
administration. The writes in the interface are on the order board: moving a
maintenance order through its states, requesting a work permit for it, and
moving that permit through its own states.

The three screenshots are from release 0.2.0, whose number they show. In the one
of the audit timeline, the entries lack the line that says what they concern. The
one of the order board shows no permits and no **Request permit** button. The
text describes release 0.4.0. The screenshots show neither the **Language** selector
nor a page in another language.

## The header

Present on every view.

| Element | What it does |
|---------|--------------|
| Title and version | Read from the running service — `version 0.4.0 - API at /api/v1` |
| **API token** field | Where you paste your token. Masked as a password field. |
| **Use token** | Applies it: confirms the identity and reloads the current view |
| **Forget token** | Removes it from the browser and clears the view |
| **Language** selector | Chooses the language of the page — see [The language of the page](#the-language-of-the-page) |
| Identity line | Who the token belongs to, and whether it may write |
| Storage note | Where the token is being kept, and the risk |
| Banner | Errors that concern the whole page rather than one view |

The identity line is worth reading every time you switch tokens:

> Token belongs to Priya Sharma (priya-eng), role engineer - may run workflow
> actions, subject to its site grants.

and for a viewer:

> Token belongs to Vera Lindqvist (vera-viewer), role viewer - may read only.

with no token at all:

> No token entered. The API answers nothing but /health without one.

The page can see your **role** — it asks `/me` — but it cannot see your
**grants**, because only an admin token may read those. It does not need to: a
token writes where it reads, so what the page shows is within your reach. If your
grants change after the page has loaded, an action on a record they no longer
cover answers 404, as if the record did not exist. Reload the page.

## The language of the page

The page is written in eleven languages. The **Language** selector in the header,
next to a globe, lists each one under its own name:

| Code | Language | In the selector |
|------|----------|-----------------|
| `en` | English | English |
| `es` | Spanish | Español |
| `zh-Hans` | Chinese, simplified script | 简体中文 |
| `ar` | Arabic | العربية |
| `de` | German | Deutsch |
| `hi` | Hindi | हिन्दी |
| `th` | Thai | ไทย |
| `pl` | Polish | Polski |
| `fr` | French | Français |
| `ru` | Russian | Русский |
| `ja` | Japanese | 日本語 |

A change takes effect at once, without a reload. The view, the token field, an
open form with what you typed, and the selected asset stay as they were.

If the page cannot load a language, it stays in the language that it shows and
says so next to the selector. Choose the language again to try once more.

The page chooses the language of a visit in this order:

1. `?lang=<code>` in the address, as in `/ui/?lang=de#/board`. It holds for that
   visit and leaves your stored choice alone.
2. The language you chose in the selector on an earlier visit. It is kept in this
   browser, in `localStorage` under `cfm.lang`. A browser that refuses storage
   keeps the choice until the page is reloaded.
3. The language of the browser. Any Chinese gives the simplified script.
4. English.

The choice belongs to the browser. It is not part of your token or your account,
and the API is not told.

**What follows the language**

- Every sentence, label and button of the page.
- The names of statuses, roles, criticalities, kinds of location and of order,
  the steps of an order and of a permit with their fields, and the kinds of audit
  event. English shows these as the API sends them, such as `in_progress`.
- The heading and the hint of a refusal.
- The separators of a count: `1,234` in English, `1.234` in German, and a space
  that does not break in French, in Russian and, from five digits on, in Polish.
  The digits are Latin in every language.

**What stays as it is**

- Data: names, titles, descriptions, scopes, reasons, notes, user names and
  identifiers are shown as they were entered.
- The sentences of the server. Under the heading of a refusal, the detail is in
  English and the error code is as the API sent it. Quote both when you ask for
  help.
- Dates and times. They read `2027-01-02 01:50:20 UTC` in every language: the
  Gregorian calendar, year first, in UTC.
- What you type, and the JSON of an audit entry.
- This manual, the administrator guide, the API with its documentation, and the
  command line `cfm`. They are in English.
- One sentence of the page: "The text of the page could not be loaded. Reload the
  page." The page shows it when it cannot load its English text, and then it has
  no other language to say it in.

Arabic is written from right to left, and the page mirrors with it. JSON,
identifiers, error codes, dates and numbers keep their direction, left to right.

A sentence that a language lacks is shown in English.

The translations were written without a review by native speakers of each language. If a sentence is wrong or awkward, open an issue with the language, the English text and a better wording.

## Asset tree

`/ui/#/tree`

![The asset tree view](../../assets/screenshots/tree.png)

The location hierarchy as a set of expandable nodes, with the assets recorded
against each one filed underneath it and a count on every branch. Each node
shows its kind as a badge, its code in bold, and its name; each asset shows its
tag, name, status, and criticality.

Everything starts expanded. Nodes are ordinary disclosure widgets, so they work
from the keyboard and read correctly to a screen reader.

Above the tree, the totals as the API counted them:

> 7 locations and 7 assets, as counted by the API.

### The asset detail panel

Clicking an asset fills the panel on the right:

```
UPS-C-01 - UPS System 1
Status          operational
Criticality     critical
Type            ups
Site            4e8736b8-1dd7-4852-8fa7-98890c008028
Location        L1-ELEC - Electrical Room 1A
Location kind   room
Asset id        1cbe74a4-fbc4-4954-a114-efaa90f22e4d
Created         2027-01-02 01:50:20 UTC
Updated         2027-01-02 01:50:37 UTC
```

This is the fastest way to get an asset's id for an API call: click it and copy.

The panel shows the asset record and nothing else — no orders, no incidents, no
tests, no constraints, no evidence. To find out whether this UPS is under a
redundancy constraint you must ask the API
([Operational constraints](09-operational-constraints.md#finding-constraints)).

### What it will not do

Everything except looking. No creating, editing, moving, or transitioning
assets; no adding locations; no search box; no filter. On an estate of a few
hundred assets, you scroll.

If a location's parent or an asset's location is missing from what was loaded,
the view says so in a warning rather than guessing a position for it — it will
never invent a place in the tree.

## Order board

`/ui/#/board`

![The order board view](../../assets/screenshots/board.png)

Every maintenance order as a card, in five columns by status: Draft, Scheduled,
In progress, Done, Cancelled. Each column shows its count. Each card shows the
title, type and status badges, the asset tag and name, the due date, the
description, and the completion notes when there are any.

**This is the only place in the product where you can change anything without
using the API.**

### Running an action

The buttons of an order are the transitions its current status allows, and
**Request permit** where a permit can be requested
([Permits on a card](#permits-on-a-card)):

| Column | Buttons |
|--------|---------|
| Draft | Schedule, Cancel |
| Scheduled | Start, Cancel, Request permit |
| In progress | Complete, Cancel, Request permit |
| Done | none — *"The API allows no further transitions from done."* |
| Cancelled | none — *"The API allows no further transitions from cancelled."* |

**Schedule** and **Start** run immediately. **Complete** and **Cancel** open a
small form first, because they carry a note:

- **Complete** requires completion notes — *"The API requires this note and
  rejects the action without it."*
- **Cancel** takes an optional reason — *"Optional; the API accepts this action
  with or without a note."*

Confirm or discard. While the request is in flight the card says *"Sending
complete…"*; on success it repaints with the new status and says:

> The API moved this order to in_progress.

The board never reloads the page and never re-fetches the whole list. Only the
card that changed is updated, from the order or the permit the API returned.
After each action, completed or refused, the board also reads the permits of
that order again, and after a refusal the order itself. The card then shows
what another user changed in the meantime. The other cards keep what they
showed, and an open form on one of them keeps what you typed.

**An action is sent once.** From the press until the card has been read again,
every button and field of that card is off, those of its permits included. A
second press, or Enter in a form, sends nothing. The controls come back whatever
the answer was, and also when none came. The other cards stay usable meanwhile.

With the keyboard, the focus goes from the button to the card when you press it,
and stays on the card when the answer comes, also when the card moves to another
column. A refused start that opens the request form puts the focus in its field.
If you have moved on to another card, the answer leaves the focus there. A screen
reader is told that the card is busy until its controls come back.

### When a card cannot be read again

If that read fails, the card keeps the result of the action and adds:

> **This card may be out of date: it could not be read again.**

Press **Read again** under it. The card then reads the order and its permits once
more. The notice goes when that read succeeds and stays when it fails again.
What you are writing in a form of the card stays, as long as the card still offers
that action.

After a permit action the board reads the permits and not the order, so such an
action alone does not take the notice away.

### Permits on a card

A card lists the work permits of its order under **Work permits**, oldest
first. Each shows its scope, its status, who requested it, who issued it, and
the note it ended with.

With a token that may write, a card at `scheduled` or `in_progress` has a
**Request permit** button. It opens a form for the scope, which the API
requires. The request is recorded under your username and names no procedure.
A permit under a procedure is requested through the API
([Requesting a permit](08-work-permits.md#requesting-a-permit)).

The buttons on a permit depend on its status and on who requested it:

| Permit | You requested it | Somebody else requested it |
|--------|------------------|----------------------------|
| `requested` | Withdraw permit | Issue permit, Decline permit |
| `issued` | Close permit, Revoke permit | Close permit, Revoke permit |
| `closed`, `revoked`, `withdrawn`, `declined` | none | none |

**Issue permit** runs immediately. **Decline permit**, **Withdraw permit** and
**Close permit** open a form for a note that the API requires. **Revoke permit**
opens one for an optional reason. On success the card says:

> The API moved this permit to issued.

The page learns your username from `/me` when it loads. The API applies its own
rules to each request ([Work permits](08-work-permits.md)).

### When the API refuses

The refusal is shown on the card, verbatim, with its error code. Pressing
**Start** on an order whose redundant partner is already being worked on:

> **Refused (409): conflicts with the current state**
>
> Constraint 'UPS redundancy pair' (1c9830f9-3217-43a2-a3d2-2ca043e67ede) allows
> only one of its member assets under maintenance at a time; order
> 3b0e2d63-7d6f-42d4-8156-89efa5b65161 ('Quarterly UPS inspection') is already in
> progress on asset 1cbe74a4-fbc4-4954-a114-efaa90f22e4d.
>
> `maintenance_order.mutual_exclusion_conflict`

The board quotes whatever the API sent. If your grants do not cover the site
the blocking order is on, what the API sent names the constraint and stops
there, and that is what the card shows — the board adds nothing and hides
nothing of its own.

The order stays where it was and the button comes back, unless another user
moved the order in the meantime. Fix the cause and press it again.
[Error messages explained](17-error-messages.md) covers what each status
means.

What the page itself advises under a refusal depends on what the card read after
it. When that read succeeds, the advice to check your token, your grants or the
connection is left out, because the read has shown that they work. The heading
and the sentence of the API stay.

**Start** is also refused while no permit of the order is issued
([Work permits](08-work-permits.md#what-a-permit-blocks)). If the order has no
permit that is requested or issued, the card opens the request form, with the
cursor in its field:

> **Refused (409): this order needs an issued work permit**
>
> Request the permit in the form below. Another user issues it, and then the
> order can start.

The detail of the API and `maintenance_order.permit_required` follow.

If a permit of the order is already requested, the card says so and opens no
form:

> **Refused (409): this order needs an issued work permit**
>
> A permit of this order is requested and not issued yet. A user other than its
> requester issues it, and then the order can start.

Somebody else issues the permit from their own page. Nothing on your page
changes at that moment. Press **Start** again: the card then shows the permit
as the API has it, issued or still requested.

If a permit was issued between the refusal and the read that follows it, the card
opens no form either:

> **Refused (409): this order needs an issued work permit**
>
> A permit of this order is issued now, so the action can be sent again.

If another user moved the order on in the meantime, or the card could not be read
again, the card shows the refusal without advice about a permit.

### With a viewer token

No action buttons appear anywhere, on orders or on permits, and the board says
why. The permits of each order are still listed.

> **This token may read but not write.** Its role is not engineer or admin, so
> the API would refuse every workflow action with 403. No actions are offered
> rather than offering ones that cannot succeed.

If `/me` did not answer, the board cannot tell whether you may write and offers
nothing, saying so.

### What it will not do

No creating orders, no editing them, no filtering by asset or status, no
sorting, no search, no view of an order's evidence, and no procedure on a
permit that is requested here. Cards are ordered by creation time within their
column, oldest first. Every order and every permit that your grants cover is
loaded, in pages of 200 — fine for a demo campus, and something to be aware of
on a real estate.

## Audit timeline

`/ui/#/audit`

![The audit timeline view](../../assets/screenshots/audit.png)

The audit trail, newest first, fifty entries at a time. Each entry shows:

- the timestamp, in UTC
- the actor, the action as a badge, and the entity type and id
- what the entry concerns — *"Concerns site:…"*, *"Concerns installation."* or,
  before release 0.3.1, *"Recorded before entries named the site they concern."*
- the authorization scope — *"Authorized by scope installation."* or *"No site
  scope recorded for this action."*
- what the answer leaves out, if anything — *"Withheld, as it may tell of a site
  you cannot read: before."*
- collapsible **Before** and **After** payloads, as formatted JSON

At the top, the position:

> Showing the 50 most recent of 157 entries. The trail is append-only: the API
> only adds entries to it and the database refuses updates and deletes on it
> outright, so every line above is permanent.

At the bottom, **Load older entries**, which appends the next fifty and becomes
**All entries loaded** at the end. Alongside it, an honest caveat:

> Paging is by offset, so an entry written while you page can shift the window
> by a line.

The order is exactly the order the API reports — the page never re-sorts.

### What it will not do

No filtering by entity, actor, action, or date; no search; no export; no link
from an entry to the record it concerns. Everything
[your token may read](14-audit-trail.md#what-you-see-of-the-trail) is here, in
one stream, and finding one thing in it means paging or using the API's filters
([The audit trail](14-audit-trail.md#over-the-api)).

This is nonetheless the only place in the interface where procedures, permits,
incidents, commissioning tests, punch items, and evidence appear at all — as
audit lines.

## Practical notes

- **The token lives in this browser.** It survives reloads. Press **Forget
  token** when you finish on a shared machine.
- **Views do not refresh themselves.** Nothing polls; there are no live updates.
  Reload to see somebody else's changes.
- **Each view has its own address.** `#/tree`, `#/board`, `#/audit` are
  bookmarkable and shareable — the recipient still needs their own token.
- **Errors are the API's, not the page's.** When something is refused, the
  heading is the page's, in your language, and the sentence under it came from
  the server, in English. Quote that sentence, including the error code, when
  asking for help.

---

[← The audit trail](14-audit-trail.md) · [Manual index](README.md) · [Next: Common workflows →](16-common-workflows.md)
