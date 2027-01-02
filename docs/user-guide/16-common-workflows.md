# 16. Common workflows

[← The web interface](15-web-interface.md) · [Manual index](README.md) · [Next: Error messages explained →](17-error-messages.md)

Three complete jobs, run end to end. Every request and response below was
executed against version 0.4.0 with the demo dataset seeded; the identifiers are
from that run and will differ on yours.

Throughout:

```
export API=http://localhost:8000/api/v1
export PRIYA=<priya-eng's token>     # does the work
export MARCO=<marco-eng's token>     # does the second half
```

Two engineers are needed. That is not a convention of these examples — it is
enforced, at three separate points in the first workflow alone.

---

## Workflow 1: planned UPS maintenance, end to end

**The job.** UPS System 1 needs its battery string A replaced. It is one half of
a redundant pair, so the work must not overlap with anything on UPS System 2. It
must be done under an approved procedure, authorized by a second person, and
evidenced.

**What it will demonstrate.** Four-eyes approval, four-eyes permit issue, the
redundancy constraint firing, the permit gate on completion, evidence with a
verifiable hash, and the audit trail that results.

### Step 1 — Find the asset

There is no search. List the site's critical assets and read:

```
$ curl -H "Authorization: Bearer $PRIYA" \
    "$API/assets?site_id=4e8736b8-1dd7-4852-8fa7-98890c008028&criticality=critical"
```

```
UPS-C-01  1cbe74a4-fbc4-4954-a114-efaa90f22e4d  operational
UPS-C-02  6dcdea1f-b6e1-4026-b1e1-49640bf5bf39  operational
GEN-C-01  5d6fd6a6-c4ec-4da5-8968-5fbe237186bc  operational
```

Alternatively, click the asset in the [asset tree](15-web-interface.md#asset-tree)
and copy its id from the detail panel.

### Step 2 — Check what constrains it

Do this **before** planning anything. Nothing will remind you:

```
$ curl -H "Authorization: Bearer $PRIYA" \
    "$API/constraints?asset_id=1cbe74a4-fbc4-4954-a114-efaa90f22e4d"
```

```
active  mutual_exclusive_maintenance  UPS redundancy pair
        UPS 1 and UPS 2 back each other; only one may be worked on at a time.
```

Now you know the work must not overlap with UPS-C-02.

### Step 3 — Draft the procedure (Priya)

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"kind":"mop","title":"UPS battery string replacement",
         "steps":["Confirm the redundant UPS is carrying the load and is healthy.",
                  "Transfer UPS 1 to maintenance bypass and confirm the bypass is closed.",
                  "Isolate the battery string and verify zero volts at the terminals.",
                  "Replace the string, torque the links, and record the cell voltages.",
                  "Return to normal operation and confirm the transfer with operations."]}' \
    $API/procedures
```

```
{
  "id": "30eecfc5-16df-4f21-872d-c61f0648d118",
  "kind": "mop", "status": "draft", "version": 1,
  "last_edited_by": "priya-eng", "approved_by": null, …
}
```

Skip this step if an approved procedure already exists — the demo campus ships
an approved MOP for CRAC fan replacement.

### Step 4 — Approve it (Marco)

Priya cannot approve her own draft:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" $API/procedures/30eecfc5-…/approve
{"status":409,"error_code":"procedure.approver_must_differ",
 "detail":"A procedure must be approved by someone other than the author of its last draft edit ('priya-eng')."}
```

Marco can:

```
$ curl -X POST -H "Authorization: Bearer $MARCO" $API/procedures/30eecfc5-…/approve
{"id":"30eecfc5-…","status":"approved","version":1,
 "last_edited_by":"priya-eng","approved_by":"marco-eng",
 "updated_at":"2027-01-02T01:50:36.102824Z", …}
```

**Four eyes, one.**

### Step 5 — Create the maintenance order (Priya)

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"order_type":"preventive","asset_id":"1cbe74a4-fbc4-4954-a114-efaa90f22e4d",
         "title":"UPS 1 battery string replacement",
         "description":"Replace battery string A under the approved MOP; UPS 2 carries the load.",
         "due_date":"2027-02-12"}' \
    $API/maintenance-orders
```

```
{
  "id": "b9451976-031b-449b-b49e-3f801c0b8772",
  "order_type": "preventive", "status": "draft",
  "asset_id": "1cbe74a4-fbc4-4954-a114-efaa90f22e4d",
  "title": "UPS 1 battery string replacement",
  "due_date": "2027-02-12", "completion_notes": null,
  "created_at": "2027-01-02T01:50:36.160694Z", …
}
```

### Step 6 — Schedule it

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" $API/maintenance-orders/b9451976-…/schedule
{"id":"b9451976-…","status":"scheduled", …}
```

Also available as **Schedule** on the [order board](15-web-interface.md#order-board).

This step is not optional bureaucracy: a permit cannot be requested against a
draft order.

### Step 7 — Request the permit, under the approved procedure (Priya)

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"order_id":"b9451976-031b-449b-b49e-3f801c0b8772",
         "procedure_id":"30eecfc5-16df-4f21-872d-c61f0648d118",
         "scope":"Replace battery string A of UPS-C-01 in Electrical Room 1A; UPS on maintenance bypass."}' \
    $API/work-permits
```

```
{
  "id": "906ba942-dfa5-467e-8cd4-d5b295a68d7f",
  "order_id": "b9451976-031b-449b-b49e-3f801c0b8772",
  "procedure_id": "30eecfc5-16df-4f21-872d-c61f0648d118",
  "scope": "Replace battery string A of UPS-C-01 in Electrical Room 1A; UPS on maintenance bypass.",
  "status": "requested",
  "requested_by": "priya-eng", "issued_by": null, …
}
```

The `scope` text is what a technician reads on site. Write it for them.

### Step 8 — A second actor issues it (Marco)

The requester cannot:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" $API/work-permits/906ba942-…/issue
{"status":409,"error_code":"work_permit.issuer_must_differ",
 "detail":"A work permit must be issued by someone other than its requester ('priya-eng')."}
```

Marco issues:

```
$ curl -X POST -H "Authorization: Bearer $MARCO" $API/work-permits/906ba942-…/issue
{"id":"906ba942-…","status":"issued",
 "requested_by":"priya-eng","issued_by":"marco-eng",
 "updated_at":"2027-01-02T01:50:36.382845Z", …}
```

**Four eyes, two.** Marco could also have declined the request, and Priya could
have withdrawn it
([Work permits](08-work-permits.md#withdrawing-or-declining-a-request)).

### Step 9 — Start the order, and meet the constraint check

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" $API/maintenance-orders/b9451976-…/start
{"id":"b9451976-…","status":"in_progress","updated_at":"2027-01-02T01:50:36.491557Z", …}
```

Work is now in progress on UPS-C-01. This is the moment the redundancy
constraint takes effect. A colleague who now tries to start work on UPS-C-02 —
having scheduled it and had its permit issued, perfectly legitimately — is
stopped:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" $API/maintenance-orders/37167365-…/start
{
  "status": 409,
  "error_code": "maintenance_order.mutual_exclusion_conflict",
  "detail": "Constraint 'UPS redundancy pair' (1c9830f9-3217-43a2-a3d2-2ca043e67ede) allows only one of its member assets under maintenance at a time; order b9451976-031b-449b-b49e-3f801c0b8772 ('UPS 1 battery string replacement') is already in progress on asset 1cbe74a4-fbc4-4954-a114-efaa90f22e4d."
}
```

The same message appears on the order board card when they press **Start**.

**The permit was checked too.** Had Marco not issued it, this start would have been
refused with `maintenance_order.permit_required`. The asset's own status is
untouched:

```
$ curl -H "Authorization: Bearer $PRIYA" $API/assets/1cbe74a4-…
UPS-C-01  operational   (updated_at still 2027-01-02T01:50:20.484088Z)
```

### Step 10 — Take the asset out of service

If the equipment really is out of service, say so:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"to_status":"under_maintenance"}' $API/assets/1cbe74a4-…/transition
UPS-C-01  under_maintenance
```

Nobody will do this for you, and the inventory is wrong until somebody does.

### Step 11 — Do the work, and attach the evidence

While the order is `in_progress`, attach what proves the work:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" \
    -F "file=@battery-cell-voltages.txt;type=text/plain" \
    -F "note=Cell voltages recorded after the string was replaced." \
    $API/maintenance-orders/b9451976-…/evidence-files
```

```
{
  "id": 1,
  "evidence_object": {
    "id": "33fb266d-c8af-4dd4-89fb-794134a5ff0f",
    "sha256": "c8d9ebc9ba76c75016b96078b2df22acde619cae1df891d238123541884d8c99",
    "size_bytes": 122, …
  },
  "filename": "battery-cell-voltages.txt",
  "content_type": "text/plain",
  "declaration_origin": "attach",
  "order_id": "b9451976-031b-449b-b49e-3f801c0b8772",
  "note": "Cell voltages recorded after the string was replaced.",
  "attached_by": "priya-eng",
  "attached_at": "2027-01-02T01:50:36.921051Z"
}
```

Check the hash against the file on your own machine:

```
$ sha256sum battery-cell-voltages.txt
c8d9ebc9ba76c75016b96078b2df22acde619cae1df891d238123541884d8c99  battery-cell-voltages.txt
```

They agree, so the bytes recorded are the bytes you sent.

### Step 12 — Try to complete, and meet the permit gate

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"completion_notes":"String replaced; all cells within tolerance."}' \
    $API/maintenance-orders/b9451976-…/complete
{"status":409,"error_code":"maintenance_order.open_permit",
 "detail":"The maintenance order still has an issued work permit open; close or revoke the permit before completing the order."}
```

The permit counts twice: the order started because the authorization had been
*given*, and it ends once the authorization has been *closed out*.

### Step 13 — Close the permit

A completion note is required:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{}' $API/work-permits/906ba942-…/close
{"status":422,"error_code":"api.validation_failed",
 "invalid_params":[{"name":"body.completion_note","reason":"Field required"}]}
```

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"completion_note":"Work finished, bypass removed, UPS back on inverter; area left clear."}' \
    $API/work-permits/906ba942-…/close
{
  "id": "906ba942-…", "status": "closed",
  "requested_by": "priya-eng", "issued_by": "marco-eng",
  "completion_note": "Work finished, bypass removed, UPS back on inverter; area left clear.",
  "updated_at": "2027-01-02T01:50:37.196204Z", …
}
```

Closing is *not* four-eyes — the requester may close their own permit. Only
issuing needs the second person.

### Step 14 — Complete the order

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"completion_notes":"Battery string A replaced. Cell voltages recorded in the attached evidence file. UPS returned to normal operation."}' \
    $API/maintenance-orders/b9451976-…/complete
```

```
{
  "id": "b9451976-031b-449b-b49e-3f801c0b8772",
  "status": "done",
  "completion_notes": "Battery string A replaced. Cell voltages recorded in the attached evidence file. UPS returned to normal operation.",
  "updated_at": "2027-01-02T01:50:37.244801Z", …
}
```

Also available as **Complete** on the order board, which opens a form for the
notes.

### Step 15 — Return the asset to service

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"to_status":"operational"}' $API/assets/1cbe74a4-…/transition
UPS-C-01  operational
```

And UPS-C-02 may now be worked on — the constraint released the moment the first
order left `in_progress`.

### What the record now proves

Ordered by audit id, the trail across the procedure, the order, the permit, and
the asset:

```
#73  01:50:35  priya-eng  procedure          created
#74  01:50:36  marco-eng  procedure          status_changed      (approved)
#75  01:50:36  priya-eng  maintenance_order  created
#76  01:50:36  priya-eng  maintenance_order  status_changed      (scheduled)
#77  01:50:36  priya-eng  work_permit        created             (requested)
#78  01:50:36  marco-eng  work_permit        status_changed      (issued)
#79  01:50:36  priya-eng  maintenance_order  status_changed      (in_progress)
#84  01:50:36  priya-eng  asset              status_changed      (under_maintenance)
#85  01:50:36  priya-eng  maintenance_order  evidence_attached
#86  01:50:37  priya-eng  work_permit        status_changed      (closed)
#87  01:50:37  priya-eng  maintenance_order  status_changed      (done)
#88  01:50:37  priya-eng  asset              status_changed      (operational)
```

Read as evidence, that sequence establishes:

- **Two people were involved, and which parts each did.** Marco approved the
  procedure and issued the permit; Priya wrote the procedure, ran the work, and
  closed it out. Entries 74 and 78 are the only ones with Marco's name, and they
  are exactly the two controls.
- **The work was authorized before it began.** Entry 78 (issued) precedes entry
  79 (started) by 86 milliseconds. With the default settings the software
  requires that order: it refuses to start an order that has no issued permit
  ([Work permits](08-work-permits.md#what-a-permit-blocks)).
- **The procedure existed and was approved before the permit named it.** Entries
  73 and 74 precede 77.
- **The redundant unit was protected throughout**, because the constraint
  refused every attempt to start work on it while entry 79's order was open.
- **The evidence is exactly the file that was attached.** Entry 85 carries
  `sha256: c8d9ebc9…`, the object row carries it, and the store holds the bytes
  under it. Downloading re-hashes and compares before serving.
- **None of it can be changed.** Every line above is in an append-only table
  that the database refuses to update or delete
  ([The audit trail](14-audit-trail.md#why-it-cannot-be-changed)).

What it does **not** establish: that anyone read the procedure, that the permit
was on site, that the work matched the scope, or that the cell voltages in the
file were measured rather than typed. Those remain human facts.

---

## Workflow 2: a commissioning test fails and becomes a punch item

**The job.** CRAC unit 2 is being brought into service. Its condensate alarm
failed on first test; the wiring has been re-terminated and it needs retesting.

### Step 1 — Create the test

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"asset_id":"d998178f-50d8-4f8f-a734-2dbcc6e7918d",
         "title":"CRAC unit 2 condensate alarm retest",
         "planned_date":"2027-01-04"}' \
    $API/commissioning-tests
{"id":"9b576b4f-dc76-4dd5-b432-bb0e1c87752a","status":"pending",
 "executed_by":null,"witnessed_by":null,"evidence":[], …}
```

Add `procedure_id` if the test runs to an approved procedure.

### Step 2 — Record evidence *while it is pending*

Text notes:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"note":"Float switch continuity confirmed at the unit; wiring re-terminated."}' \
    $API/commissioning-tests/9b576b4f-…/evidence
```

Files:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" \
    -F "file=@alarm-log.txt;type=text/plain" \
    -F "note=Head-end log covering the retest window." \
    $API/commissioning-tests/9b576b4f-…/evidence-files
{"id":2,"evidence_object":{"sha256":"302405b28c06b3e12b18332e2ad157d673816c7dae22c1236461e4f336f7a648", …}}
```

**Both routes close permanently the moment the result is recorded.** Attach
everything now.

### Step 3 — Record the result, with a witness

The executor cannot witness their own test:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"witness":"priya-eng"}' $API/commissioning-tests/9b576b4f-…/fail
{"status":409,"error_code":"commissioning_test.witness_must_differ",
 "detail":"A commissioning test must be witnessed by someone other than its executor ('priya-eng')."}
```

Nor can somebody who does not hold an account here:

```
$ curl … -d '{"witness":"someone-not-here"}' …/fail
{"status":422,"error_code":"commissioning_test.witness_not_active_user",
 "detail":"The witness must be an active user whose grants cover this test's site; 'someone-not-here' is not."}
```

With Marco witnessing:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"witness":"marco-eng",
         "evidence_note":"Simulated overflow still did not raise the alarm at the head end."}' \
    $API/commissioning-tests/9b576b4f-…/fail
```

```
{
  "status": "failed",
  "executed_by": "priya-eng",
  "witnessed_by": "marco-eng",
  "evidence": [
    {"id":5,"note":"Float switch continuity confirmed at the unit; wiring re-terminated.",
     "actor":"priya-eng","recorded_at":"2027-01-02T01:50:37.643191Z"},
    {"id":6,"note":"Simulated overflow still did not raise the alarm at the head end.",
     "actor":"priya-eng","recorded_at":"2027-01-02T01:50:37.846487Z"}
  ], …
}
```

**Four eyes, three.** The result is now permanent — `failed` is terminal, and a
retest is a new test.

### Step 4 — Open the punch item

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"category":"defect","severity":"major",
         "description":"Alarm still does not reach monitoring after re-termination; suspect the head-end point mapping.",
         "due_date":"2027-01-18"}' \
    $API/commissioning-tests/9b576b4f-…/punch-item
```

```
{
  "id": "1bcafd44-307c-49d3-9708-8e13a09bc394",
  "asset_id": "d998178f-50d8-4f8f-a734-2dbcc6e7918d",
  "category": "defect", "severity": "major", "status": "open",
  "title": "CRAC unit 2 condensate alarm retest",
  "due_date": "2027-01-18", …
}
```

The test now carries `punch_item_id`, and the title defaulted to the test's —
which names the test rather than the fault. Pass a `title` and avoid that.

### Step 5 — Work it, and have somebody else verify

Closing straight from `open` is refused:

```
{"status":409,"error_code":"punch_item.invalid_transition",
 "detail":"Punch item status cannot change from 'open' to 'closed'; allowed: in_progress."}
```

Priya takes it on:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" $API/punch-items/1bcafd44-…/start
{"status":"in_progress","started_by":"priya-eng", …}
```

and is now barred from closing it:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"closing_note":"Fixed."}' $API/punch-items/1bcafd44-…/close
{"status":409,"error_code":"punch_item.verifier_must_differ",
 "detail":"A punch item must be closed by someone other than whoever started the work ('priya-eng')."}
```

Marco verifies and closes:

```
$ curl -X POST -H "Authorization: Bearer $MARCO" -H "Content-Type: application/json" \
    -d '{"closing_note":"Head-end point remapped and alarm confirmed at the monitoring station."}' \
    $API/punch-items/1bcafd44-…/close
{
  "status": "closed",
  "started_by": "priya-eng",
  "verified_by": "marco-eng",
  "closing_note": "Head-end point remapped and alarm confirmed at the monitoring station.", …
}
```

**Four eyes, four.**

### Step 6 — Retest

The defect is closed, but the *test* still says failed and always will. Create a
new commissioning test and run steps 1 to 3 again. The pair of records — failed,
then passed on retest — is the correct commissioning history.

Attach the closeout photograph to the punch item **before** step 5; a closed
item takes no more evidence.

---

## Workflow 3: an incident becomes corrective work

**The job.** The standby generator failed to start on its weekly test.

### Step 1 — Report it

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"asset_id":"5d6fd6a6-c4ec-4da5-8968-5fbe237186bc","severity":"high",
         "title":"Generator failed to start on weekly test",
         "description":"Crank attempt timed out; battery charger showing a fault light."}' \
    $API/incidents
{"id":"0a0b1917-e6a2-4802-9cd9-f06f53cd3d21","status":"open",
 "corrective_order_id":null, …}
```

### Step 2 — Start investigating

Required — an incident cannot go straight from `open` to `resolved`:

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" $API/incidents/0a0b1917-…/start-investigation
{"status":"investigating", …}
```

### Step 3 — Raise the corrective order — before resolving

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"due_date":"2027-01-08",
         "title":"Replace generator start battery and charger",
         "description":"Renew the start battery, replace the faulty charger module, retest under load."}' \
    $API/incidents/0a0b1917-…/corrective-order
```

```
{
  "id": "f5fcd9d7-6506-480d-b65f-ba3778c79387",
  "order_type": "corrective", "status": "draft",
  "asset_id": "5d6fd6a6-c4ec-4da5-8968-5fbe237186bc",
  "title": "Replace generator start battery and charger",
  "due_date": "2027-01-08", …
}
```

One only, and only while the incident is still open or investigating:

```
{"status":409,"error_code":"incident.corrective_order_exists", …}
{"status":409,"error_code":"incident.not_active",
 "detail":"A corrective order can only be created while the incident is open or investigating; this one is 'resolved'."}
```

**Raise the order before you resolve the incident.** Afterwards the link cannot
be made at all.

### Step 4 — Run the corrective order

From here it is an ordinary maintenance order: schedule it, permit it if the
work needs authorization, start it, evidence it, complete it — steps 6 to 14 of
Workflow 1. Check the generator's constraints first, exactly as in step 2.

### Step 5 — Resolve the incident

```
$ curl -X POST -H "Authorization: Bearer $PRIYA" -H "Content-Type: application/json" \
    -d '{"resolution_notes":"Charger module replaced under the corrective order; generator started on retest."}' \
    $API/incidents/0a0b1917-…/resolve
resolved | Charger module replaced under the corrective order; generator started on retest.
         | corrective: f5fcd9d7-6506-480d-b65f-ba3778c79387
```

Nothing checks that the corrective order was actually completed. The resolution
notes are your statement; name the order in them, as above.

### What the record shows

```
#104  priya-eng  incident  status_changed            {"status": "resolved", "resolution_notes": …}
#103  priya-eng  incident  corrective_order_created  {"corrective_order_id": "f5fcd9d7-…"}
#100  priya-eng  incident  status_changed            {"status": "investigating"}
#99   priya-eng  incident  created                   {"id": "0a0b1917-…", "asset_id": …}
```

with the matching `created_from_incident` entry on the order, so the link reads
from either end.

---

## The pattern behind all three

1. **Look before you plan.** Constraints, existing orders, and open punch items
   are only visible if you ask.
2. **Get the second person early.** Approvals and issues need someone else and
   there is no queue that tells them; they need to be told.
3. **Evidence before you close.** Every window shuts on the terminal state, for
   good.
4. **Write notes for a stranger.** Completion notes, closing notes, resolution
   notes, and permit scopes are the only "why" the record will ever hold.
5. **Update the asset yourself.** The equipment's status is never inferred from
   the work.

---

[← The web interface](15-web-interface.md) · [Manual index](README.md) · [Next: Error messages explained →](17-error-messages.md)
