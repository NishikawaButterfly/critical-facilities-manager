# 13. Evidence

[← Punch items](12-punch-items.md) · [Manual index](README.md) · [Next: The audit trail →](14-audit-trail.md)

Evidence is the files that back up what the record claims: the cell voltage
sheet, the thermal image, the signed permit, the instrument printout. The system
stores each file under the SHA-256 hash of its contents, records who attached it
and to what, and checks the hash again every time the file is served.

## What you can attach evidence to

Four kinds of object, and only while each is still active:

| Attach to | Active while it is | Route |
|-----------|--------------------|-------|
| Maintenance order | `draft`, `scheduled`, `in_progress` | `POST $API/maintenance-orders/{id}/evidence-files` |
| Work permit | `requested`, `issued` | `POST $API/work-permits/{id}/evidence-files` |
| Commissioning test | `pending` | `POST $API/commissioning-tests/{id}/evidence-files` |
| Punch item | `open`, `in_progress` | `POST $API/punch-items/{id}/evidence-files` |

Once the target reaches a terminal state, it takes no more evidence — ever:

```
{"status":409,"error_code":"evidence.target_not_active",
 "detail":"Evidence can only be attached while the maintenance order is active; this one is 'done'."}
```

There is no evidence on assets, locations, incidents, or procedures. An
incident's photographs go on its corrective order; an asset's certificates go on
the commissioning test that produced them.

**Attach as you go, not at the end.** Every one of these deadlines is
irreversible, and the commissioning test's is the tightest: it closes the moment
the result is recorded.

## Uploading a file

Uploading and attaching are one operation — a file cannot be stored without
being attached to something. The request is a multipart form:

```
$ curl -X POST -H "Authorization: Bearer $TOKEN" \
    -F "file=@battery-cell-voltages.txt;type=text/plain" \
    -F "note=Cell voltages recorded after the string was replaced." \
    $API/maintenance-orders/b9451976-031b-449b-b49e-3f801c0b8772/evidence-files
```

```
{
  "id": 1,
  "evidence_object": {
    "id": "33fb266d-c8af-4dd4-89fb-794134a5ff0f",
    "sha256": "c8d9ebc9ba76c75016b96078b2df22acde619cae1df891d238123541884d8c99",
    "size_bytes": 122,
    "filename": "battery-cell-voltages.txt",
    "content_type": "text/plain",
    "uploaded_by": "priya-eng",
    "created_at": "2027-01-02T01:50:36.921051Z"
  },
  "filename": "battery-cell-voltages.txt",
  "content_type": "text/plain",
  "declaration_origin": "attach",
  "commissioning_test_id": null,
  "punch_item_id": null,
  "order_id": "b9451976-031b-449b-b49e-3f801c0b8772",
  "permit_id": null,
  "note": "Cell voltages recorded after the string was replaced.",
  "attached_by": "priya-eng",
  "attached_at": "2027-01-02T01:50:36.921051Z"
}
```

| Form field | Rules |
|------------|-------|
| `file` | Required. Must have content and a usable filename. |
| `note` | Optional. Why this file evidences this record. Write one. |

**Permission:** the site of whatever you are attaching to — the same authority
as any other write on it.

### The two halves of the response

The response has two layers, and the distinction matters when someone questions
the record later:

- **`evidence_object`** — the stored content. Its `sha256` and `size_bytes` were
  measured by the server as the bytes arrived. These are facts.
- **the attachment** — the act of attaching: which record, by whom, when, with
  what note. Also facts.

`filename` and `content_type` are neither. They are what your client *declared*,
recorded as such with the attachment. A file named `signed-permit.pdf` proves
nothing about its contents; the hash does.

`declaration_origin` is `attach`: the declaration was recorded with the upload.
Attachments made before release 0.3.1 [can say something
else](#attachments-older-than-release-031).

The `evidence_object` repeats `filename` and `content_type`, and has
`uploaded_by` and `created_at` with the values of `attached_by` and
`attached_at`. Those four are deprecated there since release 0.3.1. This release
still has them, and a later one can take them out. Read them from the attachment.

### Deduplication

Content is addressed by its hash, so uploading identical bytes twice stores them
once, also when the two uploads happen at the same moment or on two sites. The
second upload gets the same `evidence_object` id and a second attachment, with
the filename and the content type that it declared itself. Nothing in the
response says whether the bytes were there before.

Attaching the same content to the *same* record twice is refused:

```
{"status":409,"error_code":"evidence.already_attached",
 "detail":"Evidence object 33fb266d-… (sha256 c8d9ebc9…) is already attached to this maintenance order."}
```

One file can legitimately evidence several records — the same test certificate
on the order and on the commissioning test — and that is allowed; the bytes are
stored once.

### Size limits

Two limits, with two different messages, both 413:

```
Over the per-file cap (25 MiB by default):
{"status":413,"error_code":"evidence.file_too_large",
 "detail":"Evidence file 'big-25p5.bin' exceeds the upload limit of 26214400 bytes."}

Over the transport limit (the file cap plus 1 MiB of multipart framing):
{"status":413,"error_code":"evidence.request_too_large",
 "detail":"The request body exceeds the evidence upload limit of 27262976 bytes (the configured file cap plus multipart framing)."}
```

The second fires while the body is still arriving, before anything is parsed.
Neither leaves anything behind: a rejected upload stores no bytes.

The cap is configurable per installation. If you routinely need to attach video
walkthroughs, ask for it to be raised deliberately — the download path buffers a
whole object in memory to verify it, and the cap is what bounds that.

### Empty and unnamed files

```
{"status":422,"error_code":"evidence.empty",
 "detail":"An evidence file needs content; the upload was empty."}

{"status":422,"error_code":"evidence.filename_required",
 "detail":"An evidence upload needs a usable declared filename."}
```

The declared filename is reduced to a single safe component: directory parts are
stripped, control characters and quotes removed, length bounded. A name that
reduces to nothing is rejected, because the filename is part of what the audit
trail records.

## Listing what is attached

```
$ curl -H "Authorization: Bearer $TOKEN" \
    $API/maintenance-orders/b9451976-…/evidence-files
```

Returns a plain list — not a paged envelope — of attachments in the order they
were made, each with its full `evidence_object`. The same endpoint pattern works
for permits, commissioning tests, and punch items. One attachment alone is at
`GET $API/evidence-attachments/{id}`, in the same form.

Reading follows the record the evidence hangs off. Listing the attachments of
an order on a site you hold no grant for answers `404` — the same answer a
missing order gets — and so do each of those attachments and the metadata and the
content of the object behind it. An evidence object attached to several records is readable as soon
as **one** of them is a record you may read, which is what keeps deduplicated
bytes usable to everyone entitled to them.

What was declared about the file follows the same line. Deduplication is by
content hash across the whole installation, and the bytes on your record may
have been uploaded on another site first. You are shown the filename, the
content type, the person and the time of an attachment that you may read, and
not those from the other site.

### Attachments older than release 0.3.1

Until release 0.3.0 an attachment had no declaration of its own. The upgrade
looked for it, and `declaration_origin` says where it was found:

| `declaration_origin` | `filename` and `content_type` |
|----------------------|-------------------------------|
| `attach` | Recorded with the upload, since release 0.3.1 |
| `audit_entry` | From the audit entry of the attachment |
| `first_ingest` | The entry was missing, and this attachment came with the first upload of the bytes: what was recorded with those |
| `unrecorded` | Not known. Both are `null` |

An `unrecorded` file downloads as `evidence-` and the first 12 characters of its
hash, with the type `application/octet-stream`, and its `evidence_object` shows
the same two values.

## Downloading and verifying

Fetch the bytes by the number of the attachment. They come under the filename
and the content type declared with it:

```
$ curl -H "Authorization: Bearer $TOKEN" -O -J \
    $API/evidence-attachments/1/content
```

The response headers:

```
HTTP/1.1 200 OK
date: Sat, 02 Jan 2027 01:50:46 GMT
server: uvicorn
content-disposition: attachment; filename="battery-cell-voltages.txt"; filename*=UTF-8''battery-cell-voltages.txt
x-content-type-options: nosniff
content-length: 122
content-type: text/plain; charset=utf-8
vary: Origin
```

Always an attachment, never rendered in the browser, and never sniffed — because
the content type is a client declaration and cannot be trusted.

An object has an address of its own too:

```
$ curl -H "Authorization: Bearer $TOKEN" $API/evidence-objects/33fb266d-…
{
  "id": "33fb266d-c8af-4dd4-89fb-794134a5ff0f",
  "sha256": "c8d9ebc9ba76c75016b96078b2df22acde619cae1df891d238123541884d8c99",
  "size_bytes": 122,
  "filename": "battery-cell-voltages.txt",
  "content_type": "text/plain",
  "uploaded_by": "priya-eng",
  "created_at": "2027-01-02T01:50:36.921051Z"
}
```

`GET $API/evidence-objects/{id}/content` serves the same bytes. If the object is
attached to several records, both routes show the declaration of the earliest
attachment that you may read. So two people with grants on different sites can
get two names for one object, and the same bytes.

### Verifying it yourself

The server re-hashes every object before it serves it, so a corrupted or missing
file is refused rather than served wrongly:

```
{"status":500,"error_code":"evidence.corrupted",
 "detail":"Evidence object … cannot be served: …"}
```

A 500 here is not a bug report — it is the system refusing to hand you evidence
it can no longer prove. Report it immediately; see
[Troubleshooting](18-troubleshooting.md).

You do not have to take the server's word for it. Hash the file you downloaded
and compare:

```
$ sha256sum battery-cell-voltages.txt
c8d9ebc9ba76c75016b96078b2df22acde619cae1df891d238123541884d8c99  battery-cell-voltages.txt
```

That is the value recorded on the object, on the attachment's audit entry, and
in the store's own path. Three independent copies of one number; if they agree,
the bytes in your hands are the bytes that were attached.

## Evidence in the audit trail

Every attachment writes an audit entry against the record it evidences:

```
{
  "id": 85,
  "occurred_at": "2027-01-02T01:50:36.922424Z",
  "actor": "priya-eng",
  "entity_type": "maintenance_order",
  "entity_id": "b9451976-031b-449b-b49e-3f801c0b8772",
  "action": "evidence_attached",
  "scope": "installation",
  "resource_scope": "site:4e8736b8-1dd7-4852-8fa7-98890c008028",
  "before": null,
  "after": {
    "attachment_id": 1,
    "evidence_object_id": "33fb266d-c8af-4dd4-89fb-794134a5ff0f",
    "sha256": "c8d9ebc9ba76c75016b96078b2df22acde619cae1df891d238123541884d8c99",
    "size_bytes": 122,
    "filename": "battery-cell-voltages.txt",
    "content_type": "text/plain",
    "note": "Cell voltages recorded after the string was replaced."
  },
  "withheld": []
}
```

The filename and the content type are the ones on the attachment. Entries of
release 0.3.0 and older also have `content_already_stored`, which says whether
the bytes were in the store before. [A reader limited to some sites is not shown
it](14-audit-trail.md#what-you-see-of-the-trail), because they may have come from
another site.

Entries made since release 0.3.1 also carry `resource_scope` and `withheld`
([The audit trail](14-audit-trail.md#what-one-entry-contains)).

Because the hash is in the audit trail, and the audit trail cannot be altered,
the link between "this record" and "these exact bytes" is fixed at the moment of
attachment.

## What cannot be done

- **Nothing can be deleted.** There is no delete endpoint for an attachment or
  an object, anywhere. A file attached to the wrong record stays attached to the
  wrong record; the correction is a note on the right one.
- **Nothing can be replaced.** Objects are write-once. A superseded document is
  a new upload alongside the old one.
- **Notes cannot be edited.** The attachment note is fixed at upload.
- **There is no way to browse evidence.** No gallery, no "all evidence for this
  asset", no search by filename. You reach a file through the record it is
  attached to, or by the id of its attachment or object. Nothing in the web interface shows evidence
  at all.

This is the same discipline as the [audit trail](14-audit-trail.md), for the
same reason: evidence that could be swapped out later would not be evidence.

---

[← Punch items](12-punch-items.md) · [Manual index](README.md) · [Next: The audit trail →](14-audit-trail.md)
