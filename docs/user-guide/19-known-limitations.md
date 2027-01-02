# 19. Known limitations

[← Troubleshooting](18-troubleshooting.md) · [Manual index](README.md) · [Next: Glossary →](20-glossary.md)

Everything this version does not do, collected in one place. Nothing here is a
defect — these are boundaries, and knowing them before you commit an estate to
the system is worth more than discovering them afterwards.

## What has no interface at all

The web interface has three views and two kinds of write, both on the order
board: moving a maintenance order through its states, and requesting a work
permit and moving it through its own. **Every other operation in this manual
requires the API.**

| Area | Interface | API |
|------|-----------|-----|
| Browsing the location hierarchy and assets | Asset tree | yes |
| Maintenance order board | Order board | yes |
| Schedule / start / complete / cancel an order | Order board | yes |
| Work permits of an order: list, request, issue, decline, withdraw, close, revoke | Order board | yes |
| Reading the audit trail | Audit timeline | yes |
| Creating or editing **anything else** | — | yes |
| Locations: create, rename, delete | — | yes |
| Assets: create, edit, move, change status | — | yes |
| Maintenance orders: create, edit | — | yes |
| Procedures: everything | — | yes |
| Work permits: a procedure on the request, filtering | — | yes |
| Constraints: everything | — | yes |
| Incidents: everything | — | yes |
| Commissioning tests: everything | — | yes |
| Punch items: everything | — | yes |
| Evidence: upload, list, download | — | yes |
| Users, tokens, site grants | — | yes |

An operator with no way to make HTTP requests can look at three things and move
an order between states. Everyone else needs `curl`, a REST client, the
generated `/docs` page, or something built on the API.

## Finding things

- **No search.** Nothing in the product searches anything: not assets by tag,
  not orders by title, not procedures, not evidence by filename. Finding
  `UPS-C-01` means listing the site's assets and reading.
- **No filter on `tag`.** Assets filter by location, site, status, and
  criticality, but not by the identifier your facility actually uses.
- **No subtree queries.** `parent_id` returns direct children only; there is no
  "everything under this building". Walk it a level at a time.
- **No date filters** except one. Orders and tests cannot be filtered by due or
  planned date. Punch items have `overdue`, and that is the only date-aware
  query in the product.
- **No audit date range.** "Everything that happened last Tuesday" means paging
  backwards until you reach it.
- **No sorting.** Lists come back oldest first by creation time. There is no
  sort parameter anywhere.

## Nothing tells you anything

There are no notifications of any kind — no email, no webhook, no in-page
indicator, no counters, no dashboard, no queue.

Nobody is told that:

- a permit is waiting to be issued,
- a procedure is waiting for approval,
- a punch item is overdue,
- an order's due date has passed,
- an incident is open and unattended,
- a commissioning test is pending.

Every one of these is a query somebody has to remember to run. The ones worth
putting on a routine:

```
$API/work-permits?status=requested        permits not issued yet, some of which can no longer be
$API/work-permits?status=issued           live authorizations
$API/procedures?status=draft              procedures waiting for approval
$API/punch-items?status=open&overdue=true late defects
$API/punch-items?severity=blocking&status=open   handover blockers
$API/incidents?status=open                unattended incidents
$API/commissioning-tests?status=pending   outstanding tests
```

## No export, no reporting

No CSV, no PDF, no printable permit, no handover pack, no signed audit report,
no bulk download of evidence. Everything leaves the system one API response at a
time. An auditor who wants the trail pages the API for it.

## A choice of language on the page, English everywhere else

The web interface can be read in eleven languages
([The language of the page](15-web-interface.md#the-language-of-the-page)).
Nothing else can:

- This manual, the administrator guide, the API with its documentation, and the
  command line are in English.
- The sentences of the server are in English. A refusal has a heading in your
  language, and the detail under it is the server's own.
- Data is never translated. A title entered in English is shown in English on an
  Arabic page.
- Dates and times have one form in every language, `2026-12-27 00:00:05 UTC`.
- On the Arabic page, JSON, identifiers, error codes, dates and numbers keep
  left to right while the rest mirrors.
- No language can be added without a new file in the package, and the page has
  no setting for a default language other than the browser's own.
- The translations were written without a review by native speakers of each
  language.

## Where the enforcement stops

The rules that exist are enforced firmly. These plausible-sounding ones do not
exist:

- **A revoked permit does not stop work that is under way.** Its order stays
  `in_progress`. The permit is checked when the order starts and when it ends.
- **The redundancy constraint fires only on `start`.** Two conflicting jobs can
  both be created and scheduled with no warning; the collision is discovered by
  whoever presses Start second, possibly with a crew already on site.
- **Constraints cannot express capacity.** One member at a time, always. There
  is no "any two of these four".
- **Asset status is never inferred.** Work in progress does not make an asset
  `under_maintenance`, and completing an order does not put it back.
- **A `blocking` punch item on a location blocks nothing.** Only on an asset does it
  have an effect: the asset cannot become `operational` until the item is closed.
- **Due dates do nothing.** No escalation, no alert, no status change.
- **Nothing checks that a corrective order was done** before its incident is
  resolved.

## Four-eyes has one blind spot

The four separation-of-duties rules compare **usernames**. One person holding
two accounts satisfies every one of them. The control is against mistakes and
casual shortcuts, not against determined circumvention.

## The commissioning witness must have an account here

A witness is named by username and must be an active user of this installation
whose grants cover the test's site. A client's representative, a third-party
commissioning agent, or a manufacturer's engineer cannot be recorded as the
witness unless somebody gives them an account and a grant on that site. The usual
workaround — an internal witness, with the external one named in an evidence
note — is weaker than the record appears, and worth raising before an acceptance
meeting rather than during one.

The witness is also never asked. They do not confirm, sign, or receive
notification of anything; the executor types their username.

## What cannot be corrected

| Recorded wrongly | Route |
|------------------|-------|
| A commissioning test result | None. Terminal. Run a new test. |
| A punch item's severity, category, title, description, or due date | None — there is no edit. Close it with an explanatory note and open a correct one, which needs a second person. |
| An order after completion or cancellation | None. Terminal. Raise a new order. |
| An incident after resolution or dismissal | None. Terminal. |
| An asset's status past a terminal state | None. `decommissioned` is final. |
| The site of an order, permit, incident, test, or punch item | None. It is where the asset or location was when the record was made, even if the asset had been entered on the wrong site. |
| A procedure after approval | New version. |
| A user's role | None. Deactivate and create a new account. |
| Evidence attached to the wrong record | None. There is no delete. Attach to the right one and explain in a note. |
| An evidence attachment note | None. Fixed at upload. |
| A location's parent | None. Create the right one, move the assets, delete the wrong one; if a punch item was ever raised on it, it stays. |
| An audit entry | Impossible by design, at the database level. |

## Relationships the model does not hold

- **No links between assets.** A PDU cannot be recorded as fed from a UPS; a UPS
  cannot own its battery strings. There is no parent-child, no feeds-from, no
  system grouping other than a constraint's membership.
- **No asset details.** No manufacturer, model, serial number, installation
  date, warranty, or commissioning date.
- **One incident, one asset.** An event affecting three units is three
  unconnected incidents.
- **One incident, one corrective order.** Further work is unlinked.
- **One test, one punch item.** Further defects are unlinked.
- **No evidence on incidents, assets, locations, or procedures.**
- **No assignee anywhere.** Nothing records who *should* do a piece of work —
  only who did, after they did it.
- **No attachments or metadata on procedures.** A procedure is a title and a
  list of sentences: no diagrams, no sub-steps, no review date, no owner.

## Scale and shape

- **Strict four-level hierarchy.** Site → building → floor → room, adjacent
  levels only. No campus of campuses, no zone between floor and room, no
  outdoor yard that is not a building.
- **Lists cap at 200 per page.** The web interface loads whole inventories in
  200-record pages, which is fine for a demo campus and worth thinking about for
  an estate of thousands.
- **Rate limiting is per process.** With several server workers, each keeps its
  own counters, so the effective threshold is multiplied by the worker count.
- **Evidence lives on one local filesystem.** No object-store backend yet.
- **Evidence downloads buffer the whole file** in order to verify it before
  serving, which is what bounds the upload cap.
- **No time zone support.** Everything is UTC, everywhere, with no display
  preference.

## What site-scoped reads still do not cover

Site grants scope reads as well as writes: a token reads the sites its grants
cover and nothing else, and an out-of-scope record answers what a missing one
does, to a read and to a write. Five edges are worth knowing before you rely on
it.

- **Installation-wide work from before release 0.3.1 is invisible to
  site-scoped readers in the audit trail.** Entries now record the site they
  concern. The older ones recorded the grant that covered the write, so a change
  made on your site under an installation-wide grant reads as `installation` and
  is not in your view. Deciding after the fact which site such an entry "really"
  belonged to would rewrite history whenever an asset had moved. See
  [The audit trail](14-audit-trail.md#entries-older-than-release-031).
- **The free text of procedures and shared constraints is not filtered.** Any
  token reads a procedure's title and steps, because the work refers to them. A
  constraint that binds one asset you can read shows you its name and
  description in full, and hides only the members outside your grants. Whoever
  wrote those texts may have named another site, its equipment, or its people.
  Nothing checks that and nothing redacts it.
- **A cross-site constraint refusal is thin, by design.** Starting an order
  held up by a `mutual_exclusive_maintenance` constraint whose blocking order
  sits on a site you cannot read is refused with a 409 naming the constraint
  and saying that a member asset outside your grants is under maintenance —
  and nothing more. No order id, no title, no asset id: a refusal does not
  hand over what a read withholds. That is the right boundary and it is also a
  real operational limit — you learn that something is being waited for, not
  what to wait for, and the person who can tell you is whoever holds a grant
  on the other site. If the work needs that detail, grant the reader the site;
  do not keep the constraint and expect the message to make up for it.
  [Operational constraints](09-operational-constraints.md#when-the-blocking-order-is-on-a-site-you-cannot-read)
  shows both messages.
- **How long an upload takes is not hidden.** Identical evidence bytes are one
  stored object for the whole installation. The answer to an upload does not say
  whether they were there before, but storing new bytes and finding old ones are
  not the same work, and nothing makes them take the same time. Somebody who can
  upload, and who has the exact bytes of a file already, might tell from many
  timings that another site holds it too.
- **Some old attachments have lost their filename.** Until release 0.3.0 the
  filename of a second upload of the same bytes was in its audit entry alone. An
  attachment whose entry is gone says `unrecorded`; see
  [Evidence](13-evidence.md#attachments-older-than-release-031).

## Administration is not site-scoped

Any admin manages users, tokens, and grants anywhere in the installation, and
reads every audit entry about them. Their own grants scope their domain reads and
writes, not whom they may administer, and there is no "administer only this site"
role.

## What is not recorded

- **No failed attempts.** A refused write leaves nothing behind.
- **No reads.** Downloading an evidence file or listing a punch list is not
  logged. There is no access log.
- **No IP address, client, or session** — only the username.
- **No reason on a change**, except where the workflow provides a note field.

---

[← Troubleshooting](18-troubleshooting.md) · [Manual index](README.md) · [Next: Glossary →](20-glossary.md)
