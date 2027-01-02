# 14. The audit trail

[← Evidence](13-evidence.md) · [Manual index](README.md) · [Next: The web interface →](15-web-interface.md)

Every write in this system appends one or more lines to the audit trail. The
trail is the only complete history the product keeps, and it is the reason the
rest of the record can be trusted: nothing in it can be changed afterwards, by
anyone, through any route.

## What one entry contains

```
{
  "id": 189,
  "occurred_at": "2027-01-02T01:50:49.276072Z",
  "actor": "priya-eng",
  "entity_type": "maintenance_order",
  "entity_id": "f49f08e5-d574-4629-8501-1fe20efa4c15",
  "action": "status_changed",
  "scope": "installation",
  "resource_scope": "site:4e8736b8-1dd7-4852-8fa7-98890c008028",
  "before": {
    "status": "in_progress",
    "completion_notes": null
  },
  "after": {
    "status": "done",
    "completion_notes": "Ran two hours at full load. No alarms."
  },
  "withheld": []
}
```

| Field | Meaning |
|-------|---------|
| `id` | A number that only ever increases. Entries are written in this order, so it is also the true sequence of events. |
| `occurred_at` | UTC timestamp of the change. |
| `actor` | The username behind the token that made the request. Not a display name, not a session. |
| `entity_type` | Which kind of object: `maintenance_order`, `asset`, `work_permit`, `procedure`, `incident`, `commissioning_test`, `punch_item`, `constraint`, `location`, `user`, `api_token`, `site_grant`. |
| `entity_id` | Which one. |
| `action` | What happened (below). |
| `scope` | The authorization that covered the write: `installation`, `site:<id>`, or null. |
| `resource_scope` | What the entry concerns: `site:<id>` for a record that belonged to a site when it was written, `installation` for what belongs to none. Null in entries older than release 0.3.1. |
| `before` | The state that changed, as it was. Null for creations. |
| `after` | The state that changed, as it became. Null for deletions. |
| `withheld` | The parts of the stored entry that this answer leaves out, because they may tell of a site you cannot read. Empty for most entries. |

`before` and `after` are **not** whole snapshots except on creation, on
deletion and when an asset changes site. For an update they carry only the
fields that actually changed — which is what makes the trail readable, and means
an entry with a small payload is a small change, not a lost one.

## The actions

| Action | Written when |
|--------|--------------|
| `created` | An object is created |
| `updated` | Editable fields change |
| `status_changed` | Any workflow transition, on any object |
| `deleted` | A location is deleted, or a site grant removed |
| `deactivated` | A user is deactivated |
| `revoked` | An API token is revoked |
| `evidence_added` | A text note is appended to a commissioning test |
| `evidence_attached` | A file is attached to any record |
| `created_from_incident` | A corrective order is raised from an incident |
| `corrective_order_created` | The matching entry on the incident |
| `created_from_commissioning_test` | A punch item is opened from a failed test |
| `punch_item_created` | The matching entry on the test |
| `transferred_out` | An asset leaves a site for another. Recorded on the site it leaves |
| `transferred_in` | The matching entry on the site it reaches |
| `constraint_joined` | A constraint is created. Recorded on each asset that it binds |
| `constraint_retired` | The constraint is retired. Recorded on each of those assets |

The paired actions are how relationships survive. Raising a corrective order
writes three entries — the order's own `created`, a `created_from_incident` on
the order, and a `corrective_order_created` on the incident — so the connection
is readable from either end even though it lives in a single field.

A move between two sites is recorded once on each of them. `transferred_out`
has the whole asset as it was on the site it left:

```
{
  "id": 190,
  "occurred_at": "2027-01-02T01:50:49.332512Z",
  "actor": "priya-eng",
  "entity_type": "asset",
  "entity_id": "56295b21-b546-4464-a098-6e910fde55ba",
  "action": "transferred_out",
  "scope": "installation",
  "resource_scope": "site:4e8736b8-1dd7-4852-8fa7-98890c008028",
  "before": {
    "id": "56295b21-b546-4464-a098-6e910fde55ba",
    "tag": "GEN-T-01",
    "name": "Mobile generator",
    "asset_type": "generator",
    "criticality": "high",
    "status": "planned",
    "location_id": "4e8736b8-1dd7-4852-8fa7-98890c008028",
    "site_id": "4e8736b8-1dd7-4852-8fa7-98890c008028"
  },
  "after": {
    "transfer_id": "0c7b6836-dd14-4b25-8c74-fe6ab553e831"
  },
  "withheld": []
}
```

`transferred_in` is the reverse: the same `transfer_id` in `before`, and in
`after` the asset as it is on the site it reached. The two have the same
`occurred_at`. A new tag or name given in the same request appears there alone,
so neither site learns from its entry where the asset came from or went. A move
within one site is a plain `updated`.

An entry about a constraint names all of its assets, on whatever sites, so it
is the installation's. `constraint_joined` and `constraint_retired` tell each
site about its own assets. They carry the constraint's id, kind and name.

## The two scopes

`scope` records the authority the write went through:

- `installation` — covered by an installation-wide grant.
- `site:4e8736b8-…` — covered by a grant on that site.
- `null` — no site check applied. User management, token management, and
  anything done by `cfm seed-demo` or `cfm bootstrap`.

A site grant is recorded in preference to an installation-wide one when both
would cover the write, so the entry names the narrowest authority that
justified it. When a write touches two sites — moving an asset — each of the two
entries has the authority used for its own site.

`resource_scope` records which site the entry concerns, whatever the authority:
the site of the order, the permit or the asset at the moment of the write. It is
stored with the entry and does not follow the asset later. Procedures,
constraints and accounts belong to no site, and their entries say
`installation`. A site is its own.

So `scope` answers "by what right was this done?" and `resource_scope` answers
"whose site was it done on?".

## What you see of the trail

The trail is scoped by the same grants as everything else, but it is scoped on
what each entry *recorded at the time*, not on where the object sits now:

- An **installation-wide grant** shows the whole trail, save the entries about
  accounts.
- A **site grant** shows the entries whose `resource_scope` is
  `site:<that site>`, whoever made them and under whichever grant. An entry of
  another site, or of the installation, is not in your view, and the `total`
  counts only what you can see.
- The **admin role** shows the entries about accounts, whatever its grants. Those
  are the ones whose `entity_type` is `user`, `api_token` or `site_grant`: they
  say who may use the system and where, which `/users` tells administrators
  alone. For anyone else no list, filter or `total` includes them.

The `id` numbers count every entry of the installation, so the ones you cannot
see leave gaps in your list. A gap does not mean that an entry was deleted.

An old entry shown to you can still have something left out. Until release 0.3.0
the entry of a file that was attached recorded whether its bytes were in the
store already, and they may have come from another site. A site reader gets that
entry without `after.content_already_stored`, and `withheld` says so. New entries
do not record it.

### Entries older than release 0.3.1

Release 0.3.0 and older recorded the authority and not the site. The upgrade
adds no site to those entries: where an asset is today does not say where it was
then. Their `resource_scope` stays null, and for a site grant they keep the rule
they were written under:

- An old entry is shown if its `scope` is `site:<your site>`. Work that was done
  on your site under an installation-wide grant says `installation`, so it stays
  out of your view. Ask somebody with an installation-wide grant for it.
- An old move between two sites is one `updated` entry that names both. It is
  shown to the readers of either site, with the other site's half left out:
  `before` or `after` is null, and so is `scope` if it names the other site.
  `withheld` lists what is missing.

An installation-wide grant shows the old entries as they are stored.

## Reading the trail

### In the web interface

The [Audit timeline](15-web-interface.md#audit-timeline) view shows the trail
newest first, fifty entries at a time, with **Load older entries** at the
bottom. Each entry shows the timestamp, actor, action, entity type and id, the
two scopes, what was withheld if anything, and collapsible **Before** and
**After** payloads. It is the only view in the product that shows procedures,
permits, incidents, tests, punch items, and evidence at all — as audit lines.

Its counter states the position plainly:

> Showing the 50 most recent of 157 entries. The trail is append-only: the API
> never writes to it from these pages and the database refuses updates and
> deletes on it outright, so every line above is permanent.

### Over the API

```
$ curl -H "Authorization: Bearer $TOKEN" \
    "$API/audit-entries?entity_type=maintenance_order&entity_id=b9451976-…"
```

| Parameter | Effect |
|-----------|--------|
| `entity_type` | One kind of object |
| `entity_id` | One object |
| `actor` | Everything one username did |
| `limit` / `offset` | Paging, newest first, 200 maximum |

There is **no date range filter**. You cannot ask for "everything last Tuesday";
you page backwards through the trail until you reach it. On a busy installation
that is the difference between an easy question and a tedious one. See
[Known limitations](19-known-limitations.md).

Three queries worth knowing:

```
The complete history of one record:
  ?entity_type=maintenance_order&entity_id=<id>

Everything one person did:
  ?actor=priya-eng

Everything that happened to one entity type:
  ?entity_type=work_permit
```

Note that `entity_id` alone works too, without `entity_type`, and is the way to
see both sides of a linked pair.

### Reading one record's life

The complete history of the UPS battery replacement from
[Workflow 1](16-common-workflows.md#workflow-1-planned-ups-maintenance-end-to-end):

```
#87  2027-01-02T01:50:37.242856Z  priya-eng  status_changed     scope=installation
#85  2027-01-02T01:50:36.922424Z  priya-eng  evidence_attached  scope=installation
#79  2027-01-02T01:50:36.466603Z  priya-eng  status_changed     scope=installation
#76  2027-01-02T01:50:36.214327Z  priya-eng  status_changed     scope=installation
#75  2027-01-02T01:50:36.162320Z  priya-eng  created            scope=installation
```

Five lines: created as a draft, scheduled, started, evidenced, completed. The
gaps in the id sequence — 77, 78, 80 to 84, 86 — are other objects' entries
interleaved in the same trail, including the permit's own creation and issue.
Query the permit separately to see those; the trail is one sequence for the
whole installation, not one per record.

## Why it cannot be changed

Three independent facts, in increasing order of strength:

1. **The API offers no write.** There is one audit endpoint and it is a `GET`.
2. **The application never updates or deletes these rows.** Recording is an
   insert and nothing else.
3. **The database refuses.** Triggers on the audit table — and on the tables of
   evidence objects, evidence attachments, evidence declarations, commissioning
   evidence, and site attributions — reject
   `UPDATE` and `DELETE` outright, and an insert that would take a stored
   row's place, whatever connects:

```
$ python -m sqlite3 cfm.db
sqlite> update audit_entries set actor='someone-else' where id=87;
IntegrityError (SQLITE_CONSTRAINT_TRIGGER): audit_entries is append-only: UPDATE is not allowed

sqlite> delete from audit_entries where id=87;
IntegrityError (SQLITE_CONSTRAINT_TRIGGER): audit_entries is append-only: DELETE is not allowed

sqlite> update evidence_objects set sha256='0000…';
IntegrityError (SQLITE_CONSTRAINT_TRIGGER): evidence_objects is append-only: UPDATE is not allowed

sqlite> delete from evidence_attachments where id=1;
IntegrityError (SQLITE_CONSTRAINT_TRIGGER): evidence_attachments is append-only: DELETE is not allowed

sqlite> update commissioning_evidence set note='x';
IntegrityError (SQLITE_CONSTRAINT_TRIGGER): commissioning_evidence is append-only: UPDATE is not allowed

sqlite> insert or replace into audit_entries select * from audit_entries where id=87;
IntegrityError (SQLITE_CONSTRAINT_TRIGGER): audit_entries is append-only: an INSERT colliding with an existing row is not allowed
```

The third is the one that matters. An application bug, a careless migration, or
somebody with a database client and good intentions all hit the same wall.
Removing history takes a deliberate step first, such as dropping the trigger.
Done as a migration, that leaves its own trace in the migration history; the
[security chapter](../admin-guide/15-security-hardening.md#6-protect-the-database-credentials)
says who could do it without one.

The database also refuses a new entry that does not say what it concerns:
`audit_entries requires a resource scope on every new entry`.

## What the trail does not tell you

Being honest about the limits is part of relying on it:

- **No reason field.** The trail records what changed, not why. Reasons live
  only where the workflow provides a field for them — completion notes, closing
  notes, resolution notes, permit scope. If why matters, write it there.
- **No IP address, client, or session.** Only the username. Two people sharing a
  token are indistinguishable.
- **No failed attempts.** A refused write — a 403, a 409, a rejected transition
  — leaves nothing behind. The trail is a record of what happened, not of what
  was tried.
- **No reads.** Downloading an evidence file, listing a punch list, or reading
  anything at all is not recorded. There is no access log in the product.
- **No export.** No CSV, no signed report, no bulk download. An auditor who
  wants the trail gets it by paging the API.

## Practical advice

- **Write notes as though they will be read by a stranger in two years**,
  because the notes are the only "why" the record will ever have.
- **Do not share tokens.** The trail's whole value is that `actor` means one
  person.
- **Query by `entity_id` when investigating**, and follow the linked entries —
  `created_from_incident`, `punch_item_created` — to the other objects involved.
- **Correct by adding.** A mistake is fixed by a new record with an explanatory
  note, never by an edit that would not be possible anyway.

---

[← Evidence](13-evidence.md) · [Manual index](README.md) · [Next: The web interface →](15-web-interface.md)
