# 8. Work permits

[← Procedures](07-procedures.md) · [Manual index](README.md) · [Next: Operational constraints →](09-operational-constraints.md)

A work permit is the authorization to carry out one maintenance order. One
person requests it; a different person issues it; it is closed with a note when
the work is done, or revoked if it should not have been given. A request that is
not issued is withdrawn or declined.

The [Order board](15-web-interface.md#permits-on-a-card) of the web interface
lists the permits of each order and offers these steps as buttons. This chapter
describes them through the API, which the board calls.

## What a permit records

| Field | Meaning |
|-------|---------|
| `order_id` | The maintenance order it authorizes. Required. |
| `procedure_id` | The approved procedure the work will follow. Optional. |
| `scope` | Free text: what exactly is authorized, and what is not. Required. |
| `status` | `requested`, `issued`, `closed`, `revoked`, `withdrawn`, or `declined`. |
| `requested_by` | Username of whoever asked. Set automatically. |
| `issued_by` | Username of whoever authorized. Set automatically on issue. |
| `completion_note` | The closing note, or the reason of a permit that was revoked, withdrawn or declined. |

The `scope` field is the permit. Everything else is metadata; the scope is
where you write what the permit actually covers, in the words a technician on
site will read. From the demo campus:

> Replace battery string A of UPS-C-01 in Electrical Room 1A; UPS on
> maintenance bypass.

## The state machine

```
requested ──┬──▶ issued ──┬──▶ closed
            │             └──▶ revoked
            ├──▶ withdrawn
            └──▶ declined
```

| Status | What it means | May move to |
|--------|---------------|-------------|
| `requested` | Asked for. Not authorization to do anything. | `issued`, `withdrawn`, `declined` |
| `issued` | Authorized. **Its order can be neither completed nor cancelled** until it leaves this state. | `closed`, `revoked` |
| `closed` | Work finished under it, with a note. **Terminal.** | — |
| `revoked` | The authorization was taken back. **Terminal.** | — |
| `withdrawn` | Whoever asked for it took the request back. It never authorized anything. **Terminal.** | — |
| `declined` | Somebody else refused the request. It never authorized anything. **Terminal.** | — |

Closing and revoking end an authorization, so a permit that was only requested
takes neither:

```
$ curl -X POST -H "Authorization: Bearer $TOKEN" $API/work-permits/{id}/revoke
{"status":409,"error_code":"work_permit.invalid_transition",
 "detail":"Work permit status cannot change from 'requested' to 'revoked'; allowed: declined, issued, withdrawn."}
```

## Requesting a permit

**In the web interface:** **Request permit** on a card of the
[Order board](15-web-interface.md#permits-on-a-card) sends a scope and no
procedure. With the API:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA_TOKEN" -H "Content-Type: application/json" \
    -d '{"order_id":"b9451976-031b-449b-b49e-3f801c0b8772",
         "procedure_id":"30eecfc5-16df-4f21-872d-c61f0648d118",
         "scope":"Replace battery string A of UPS-C-01 in Electrical Room 1A; UPS on maintenance bypass."}' \
    $API/work-permits
{
  "id": "906ba942-dfa5-467e-8cd4-d5b295a68d7f",
  "order_id": "b9451976-031b-449b-b49e-3f801c0b8772",
  "site_id": "4e8736b8-1dd7-4852-8fa7-98890c008028",
  "procedure_id": "30eecfc5-16df-4f21-872d-c61f0648d118",
  "scope": "Replace battery string A of UPS-C-01 in Electrical Room 1A; UPS on maintenance bypass.",
  "status": "requested",
  "requested_by": "priya-eng",
  "issued_by": null,
  "completion_note": null,
  "created_at": "2027-01-02T01:50:36.277381Z",
  "updated_at": "2027-01-02T01:50:36.277386Z"
}
```

Two conditions must hold:

**The order must be `scheduled` or `in_progress`.**

```
{"status":422,"error_code":"work_permit.order_not_active",
 "detail":"A work permit requires a scheduled or in_progress maintenance order; order 4e5e3943-… is 'draft'."}
```

Schedule the order first. A permit cannot be prepared against a draft, and
cannot be raised against work that is already done or cancelled.

**A named procedure must be approved.**

```
{"status":422,"error_code":"work_permit.procedure_not_approved",
 "detail":"A work permit can only reference an approved procedure; procedure 7c9f56da-… is 'draft'."}
```

Omit `procedure_id` entirely if the work needs no written procedure; the field
is optional and the system never asks why it is empty.

**Permission:** the site of the order. `requested_by` is taken from your
token — you cannot request a permit on someone else's behalf.

## Issuing a permit

```
$ curl -X POST -H "Authorization: Bearer $MARCO_TOKEN" $API/work-permits/{id}/issue
{ ... "status": "issued", "requested_by": "priya-eng", "issued_by": "marco-eng", ... }
```

No body. **The issuer must not be the requester:**

```
$ curl -X POST -H "Authorization: Bearer $PRIYA_TOKEN" $API/work-permits/{id}/issue
{"status":409,"error_code":"work_permit.issuer_must_differ",
 "detail":"A work permit must be issued by someone other than its requester ('priya-eng')."}
```

**The order must still be `scheduled` or `in_progress`.** It was when the permit
was requested, and it may have been completed or cancelled since:

```
{"status":409,"error_code":"work_permit.order_no_longer_active",
 "detail":"A work permit can only be issued while its maintenance order is scheduled or in_progress; order 9966bc15-… no longer is."}
```

**A named procedure must still be approved:**

```
{"status":409,"error_code":"work_permit.procedure_no_longer_approved",
 "detail":"A work permit can only be issued while its procedure is approved; procedure dcb17ad2-… no longer is."}
```

If the work is still to be done, request a new permit that names a current
version. A permit that was already issued when its procedure is retired stays as
it is: it can be closed or revoked, and its order cannot end until then. If the
work should not go on under that procedure, revoke it.

Both conditions hold at the moment of issue, even if somebody completes the
order, cancels it or retires the procedure at the same time.

Any engineer or admin with authority over the site may issue — there is no
separate "authorized person" register, no competency record, and no way to
restrict issuing to a named group. The control is only that it is a second
person. If your site requires a specific authorizing engineer, that is a
procedural control outside this system.

## Withdrawing or declining a request

A request that will not be issued ends in one of two ways. Which one depends on
who ends it, and both need a reason:

| Who | Action | Status |
|-----|--------|--------|
| Whoever requested the permit | `/withdraw` | `withdrawn` |
| Anybody else with authority over the site | `/decline` | `declined` |

```
$ curl -X POST -H "Authorization: Bearer $PRIYA_TOKEN" -H "Content-Type: application/json" \
    -d '{"reason":"Raised twice; the other request covers this work."}' \
    $API/work-permits/{id}/withdraw
{ ... "status": "withdrawn", "requested_by": "priya-eng", "issued_by": null,
      "completion_note": "Raised twice; the other request covers this work.", ... }
```

Each one refuses the other person:

```
$ curl -X POST -H "Authorization: Bearer $MARCO_TOKEN" … /withdraw
{"status":409,"error_code":"work_permit.withdrawer_must_be_requester",
 "detail":"A work permit can only be withdrawn by its requester ('priya-eng'); anyone else can decline it."}

$ curl -X POST -H "Authorization: Bearer $PRIYA_TOKEN" … /decline
{"status":409,"error_code":"work_permit.decliner_must_differ",
 "detail":"A work permit must be declined by someone other than its requester ('priya-eng'), who can withdraw it."}
```

The reason is stored in `completion_note`, as for a revoked permit, and the
audit trail names who ended the request. The permit was never issued, so nobody
reads an authorization in the record that nobody gave.

Both also work when the permit can no longer be issued, because its order is over
or its procedure is retired.

## Closing a permit

```
$ curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"completion_note":"Work finished, bypass removed, UPS back on inverter; area left clear."}' \
    $API/work-permits/{id}/close
```

**The completion note is mandatory:**

```
{"status":422,"error_code":"api.validation_failed",
 "invalid_params":[{"name":"body.completion_note","reason":"Field required"}]}
```

Closing is not four-eyes: the same person who requested it may close it. Only
issuing needs a second pair of eyes.

## Revoking a permit

```
$ curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"reason":"Scope superseded; the inspection was rescheduled."}' \
    $API/work-permits/{id}/revoke
{ ... "status": "revoked",
      "completion_note": "Scope superseded; the inspection was rescheduled.", ... }
```

The reason is **optional** and the body may be omitted. It is stored in
`completion_note` — the same field a closed permit uses — so read the status
alongside it. Supply a reason: a revoked permit with no explanation is a
question nobody will be able to answer later.

Use revoke when the authorization should never have been given or must be
withdrawn mid-job; use close when the work finished under it.

## What a permit blocks

**An order starts only while one of its permits is issued, and it does not end
until none of them is.**

| Question | Answer |
|----------|--------|
| Can an order start without a permit? | **No**, unless your installation has set that its asset [needs none](#work-that-needs-no-permit). |
| Can an order start with the permit still at `requested`? | **No.** Somebody else has to issue it first. |
| Does an order stop when its permit is closed or revoked? | **No.** It stays `in_progress`. Stopping the work is up to the people on site. |
| Can an order be completed with an `issued` permit outstanding? | **No.** Close or revoke the permit first. |
| Can an order be cancelled with an `issued` permit outstanding? | **No.** Close or revoke the permit first. |
| Does a permit stop anyone else working on the asset? | **No.** That is what [constraints](09-operational-constraints.md) are for. |

A start without an issued permit is refused:

```
{"status":409,"error_code":"maintenance_order.permit_required",
 "detail":"The maintenance order has no issued work permit, and work on its asset needs one before it starts; request a permit on the order and have somebody else issue it."}
```

So is a completion while a permit is issued. A cancellation gets the same answer,
with "before cancelling the order":

```
{"status":409,"error_code":"maintenance_order.open_permit",
 "detail":"The maintenance order still has an issued work permit open; close or revoke the permit before completing the order."}
```

An order may have several permits. One in the `issued` state is enough to start
it, and all of them have to leave that state before it ends.

### Work that needs no permit

An administrator can ask for a permit only from a given
[criticality](05-assets.md#about-asset_type-and-criticality) up, with
`CFM_PERMIT_REQUIRED_FROM` ([Configuration](../admin-guide/02-configuration.md)).
With `high`, for example, an order on a `high` or `critical` asset needs a permit
to start, and one on a `low` or `medium` asset does not. The setting is `low`
unless somebody changed it, so every asset needs one.

An order that needs no permit can still have one, and then does not end while it
is issued.

## Finding permits

**In the web interface:** each card of the
[Order board](15-web-interface.md#permits-on-a-card) lists the permits of its
order, and nothing filters them. With the API:

```
$ curl -H "Authorization: Bearer $TOKEN" "$API/work-permits?order_id=3b0e2d63-…"
$ curl -H "Authorization: Bearer $TOKEN" "$API/work-permits?status=issued"
```

| Parameter | Effect |
|-----------|--------|
| `order_id` | Permits for one order |
| `status` | `requested`, `issued`, `closed`, `revoked`, `withdrawn`, `declined` |

`?status=requested` is the queue of permits waiting for someone to issue them.
It also holds those that can no longer be issued. `?status=issued` is the list
of currently live authorizations across the whole installation. Those two
queries are the closest thing to a permit board the product has.

There is no filter by asset, by site, by requester, or by issuer.

## Evidence on permits

Files attach to a permit while it is still active — that is, `requested` or
`issued`. Once closed or revoked, it takes no more:

```
{"status":409,"error_code":"evidence.target_not_active",
 "detail":"Evidence can only be attached while the work permit is active; this one is 'closed'."}
```

Attach the signed permit scan, the isolation certificate, or the lock-out
register photograph before you close it. See [Evidence](13-evidence.md).

---

[← Procedures](07-procedures.md) · [Manual index](README.md) · [Next: Operational constraints →](09-operational-constraints.md)
