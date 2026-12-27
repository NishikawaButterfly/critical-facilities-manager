# 6. Maintenance orders

[← Assets](05-assets.md) · [Manual index](README.md) · [Next: Procedures →](07-procedures.md)

A maintenance order is one unit of work against one asset. It is the object the
rest of the workflow hangs from: permits authorize an order, evidence attaches
to an order, constraints are checked when an order starts.

## The two types

| Type | Meaning |
|------|---------|
| `preventive` | Planned upkeep — an inspection, a service, a scheduled replacement |
| `corrective` | A repair — something is wrong and this fixes it |

The type is chosen at creation and cannot be changed afterwards. It affects
nothing except reporting and the filter; the workflow is identical for both.

Corrective orders raised from an incident are created as `corrective`
automatically — see [Incidents](10-incidents.md).

## The state machine

```
        ┌──────────────────────────────┐
        │                              │
     draft ──▶ scheduled ──▶ in_progress ──▶ done
        │           │              │
        └───────────┴──────────────┴──▶ cancelled
```

| Status | What it means operationally | May move to |
|--------|-----------------------------|-------------|
| `draft` | The work is written down but not committed to. Nobody is expected to do it. | `scheduled`, `cancelled` |
| `scheduled` | Committed and planned. Permits may now be requested against it. | `in_progress`, `cancelled` |
| `in_progress` | The work is happening. Constraints have been checked. Evidence may be attached. | `done`, `cancelled` |
| `done` | Finished, with completion notes on the record. **Terminal.** | — |
| `cancelled` | Abandoned at whatever stage it had reached. **Terminal.** | — |

Both terminal states are permanent. There is no reopening a completed order and
no un-cancelling a cancelled one; if work turns out to be needed after all, you
raise a new order.

Attempting an illegal move names what is allowed instead:

```
{"status":409,"error_code":"maintenance_order.invalid_transition",
 "detail":"Maintenance order status cannot change from 'scheduled' to 'done'; allowed: cancelled, in_progress."}

{"status":409,"error_code":"maintenance_order.invalid_transition",
 "detail":"Maintenance order status cannot change from 'done' to 'scheduled'; allowed: none."}
```

Two requests for the same order at the same moment are handled one after the
other. The second is judged on what the first left. If that rules it out, it is
refused as above and the audit trail gets no entry for it. An
[edit](#editing-an-order) is handled the same way.

## The four transitions

Each is a separate operation with its own address. There is no "set status"
field anywhere.

### Schedule (`draft` → `scheduled`)

```
$ curl -X POST -H "Authorization: Bearer $TOKEN" $API/maintenance-orders/{id}/schedule
```

No body. This is the point at which the order becomes real: a
[work permit](08-work-permits.md) can only be requested against a `scheduled`
or `in_progress` order.

### Start (`scheduled` → `in_progress`)

```
$ curl -X POST -H "Authorization: Bearer $TOKEN" $API/maintenance-orders/{id}/start
```

No body. **An order starts only while one of its permits is issued**, unless your
installation has set that its asset needs none
([Work permits](08-work-permits.md#what-a-permit-blocks)):

```
{"status":409,"error_code":"maintenance_order.permit_required",
 "detail":"The maintenance order has no issued work permit, and work on its asset needs one before it starts; request a permit on the order and have somebody else issue it."}
```

**This is also where the redundancy check fires.** If an active
mutual-exclusion constraint contains this order's asset and another member
asset already has an order in progress, the start is refused:

```
{"status":409,"error_code":"maintenance_order.mutual_exclusion_conflict",
 "detail":"Constraint 'UPS redundancy pair' (ca6f1431-9468-40fb-a5d4-56cd1d576172) allows only one of its member assets under maintenance at a time; order 02284d4a-6d00-4062-820c-1db13c24cab0 ('UPS 1 battery string replacement') is already in progress on asset 5b0ecd1a-d74a-477e-8866-95f35a49b81c."}
```

The message names the constraint, the conflicting order, its title, and the
asset — everything you need to go and ask whether that work can wait. Two starts
at the same moment [cannot both pass](09-operational-constraints.md#two-starts-at-the-same-moment).

**Unless you could not have read that order.** When the blocking work sits on a
site your grants do not cover, the same 409 with the same `error_code` names
the constraint and says only that a member asset outside your grants is under
maintenance: no order id, no title, no asset id. A refusal does not hand over
what a `GET` on that order would have refused you. See
[Operational constraints](09-operational-constraints.md#when-the-blocking-order-is-on-a-site-you-cannot-read).

**Starting does not change the asset's status.** Move the asset to
`under_maintenance` yourself if that is true of the equipment.

### Complete (`in_progress` → `done`)

```
$ curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"completion_notes":"Battery string A replaced. Cell voltages recorded in the attached evidence file. UPS returned to normal operation."}' \
    $API/maintenance-orders/{id}/complete
```

**Completion notes are mandatory**, and nothing but whitespace does not count:

```
Omitted entirely, or empty:
{"status":422,"error_code":"api.validation_failed",
 "invalid_params":[{"name":"body.completion_notes","reason":"Field required"}]}

Whitespace only:
{"status":422,"error_code":"maintenance_order.completion_notes_required",
 "detail":"Completion notes are required to complete a maintenance order."}
```

**An issued permit blocks completion.** It blocks a
[cancellation](#cancel-from-draft-scheduled-or-in_progress) in the same way:

```
{"status":409,"error_code":"maintenance_order.open_permit",
 "detail":"The maintenance order still has an issued work permit open; close or revoke the permit before completing the order."}
```

Close the permit (with its own completion note) or revoke it, then complete the
order. Permits at `requested` do not block — only `issued` ones do. Once the
order is done or cancelled, they can no longer be issued.

### Cancel (from `draft`, `scheduled`, or `in_progress`)

```
$ curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"reason":"Deferred to the next maintenance window at the client request."}' \
    $API/maintenance-orders/{id}/cancel
```

The reason is **optional**, and the body may be omitted entirely. Supply one
anyway: an order that simply stops with no explanation is exactly the record
someone will be trying to interpret in a year.

The reason is stored in the same `completion_notes` field a completed order
uses. A cancelled order therefore shows its reason under a field named for
completion; read the `status` alongside it.

**An issued permit blocks cancellation.** Somebody may be at work under it:

```
{"status":409,"error_code":"maintenance_order.open_permit",
 "detail":"The maintenance order still has an issued work permit open; close or revoke the permit before cancelling the order."}
```

Cancelling does not close the permit for you, because only a person can say how
the work was left. [Revoke](08-work-permits.md#revoking-a-permit)
it, or close it if the work under it was finished, and then cancel the order.
The permit and the order each keep a reason of their own. Permits at `requested`
do not block, and can no longer be issued afterwards.

## Creating an order

**API only.** The web interface can move an existing order through its states
but cannot create one.

```
$ curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"order_type":"preventive","asset_id":"5b0ecd1a-d74a-477e-8866-95f35a49b81c",
         "title":"UPS 1 battery string replacement",
         "description":"Replace battery string A under the approved MOP; UPS 2 carries the load.",
         "due_date":"2027-02-12"}' \
    $API/maintenance-orders
{
  "id": "02284d4a-6d00-4062-820c-1db13c24cab0",
  "order_type": "preventive",
  "status": "draft",
  "asset_id": "5b0ecd1a-d74a-477e-8866-95f35a49b81c",
  "site_id": "c93a3f77-9529-476e-8c2d-74250e9daf0c",
  "title": "UPS 1 battery string replacement",
  "description": "Replace battery string A under the approved MOP; UPS 2 carries the load.",
  "due_date": "2027-02-12",
  "completion_notes": null,
  "created_at": "2026-12-27T00:00:13.009887Z",
  "updated_at": "2026-12-27T00:00:13.009892Z"
}
```

| Field | Rules |
|-------|-------|
| `order_type` | Required: `preventive` or `corrective` |
| `asset_id` | Required; must exist |
| `title` | Required, 1–255 characters |
| `description` | Optional free text |
| `due_date` | Required, `YYYY-MM-DD` |

Every order starts at `draft`. There is no way to create one already scheduled.
Its `site_id` is the site of the asset at that moment, and it stays with the
order if the asset [moves](05-assets.md#moving-an-asset).

`due_date` accepts dates in the past without complaint — useful when recording
work that was already overdue. Nothing in the system acts on a due date: no
alert, no escalation, no automatic status change. It is a date you can filter
and sort by, and nothing more. (Punch items are the one object with an
`overdue` filter; orders have none.)

An unknown asset, or one that your grants do not cover, is refused with
`maintenance_order.asset_not_found` (422, not 404, because the asset was a value
in your payload rather than the thing the URL addressed).

## Editing an order

`PATCH` changes `title`, `description`, and `due_date` — **only while the order
is `draft` or `scheduled`**:

```
$ curl -X PATCH -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"due_date":"2027-02-26"}' $API/maintenance-orders/{id}
```

Once work has begun, the description is frozen:

```
{"status":409,"error_code":"maintenance_order.not_editable",
 "detail":"A maintenance order can only be edited while draft or scheduled; this one is 'done'."}
```

The asset and the type can never be changed. An order raised against the wrong
asset is cancelled and re-raised.

## Finding orders

**In the web interface:** the [Order board](15-web-interface.md#order-board)
shows every order in five columns by status, with the asset tag, due date,
description, and completion notes on each card. It is the best view of the
current workload in the product.

**Over the API:**

```
$ curl -H "Authorization: Bearer $TOKEN" "$API/maintenance-orders?status=in_progress"
```

| Parameter | Effect |
|-----------|--------|
| `asset_id` | Orders against one asset |
| `status` | One workflow status |
| `order_type` | `preventive` or `corrective` |

Results come back oldest first, by creation time. There is no sort option, no
due-date filter, no "overdue" filter, and no way to list orders for a whole site
or location — you filter by one asset at a time or read the lot.

## Reading an order's history

Everything that ever happened to an order is in the audit trail:

```
$ curl -H "Authorization: Bearer $TOKEN" \
    "$API/audit-entries?entity_type=maintenance_order&entity_id=02284d4a-..."
```

```
#82  2026-12-27T00:00:14.347882Z  priya-eng  status_changed     scope=installation
#80  2026-12-27T00:00:13.979354Z  priya-eng  evidence_attached  scope=installation
#76  2026-12-27T00:00:13.415715Z  priya-eng  status_changed     scope=installation
#73  2026-12-27T00:00:13.094914Z  priya-eng  status_changed     scope=installation
#72  2026-12-27T00:00:13.011679Z  priya-eng  created            scope=installation
```

Newest first. Each `status_changed` entry carries the before and after states,
and the completion notes when they were set. See
[The audit trail](14-audit-trail.md).

---

[← Assets](05-assets.md) · [Manual index](README.md) · [Next: Procedures →](07-procedures.md)
