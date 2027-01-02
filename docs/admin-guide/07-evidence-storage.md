# 7. Evidence storage

[← Token lifecycle](06-token-lifecycle.md) · [Guide index](README.md) · [Next: The web interface →](08-web-interface.md)

Evidence files do not live in the database. They live in a directory whose
layout is derived entirely from the content of the files, and the database
holds rows that point into it by hash. That split is why the two must be backed
up together ([Backups](11-backups.md)), and it is the first thing to understand
about operating this system.

## The layout

`CFM_EVIDENCE_DIR` is the root. The application creates everything under it.
Verified, after a single upload into an empty directory:

```
incoming/
objects/
objects/86/
objects/86/6e/
objects/86/6e/866ebd9a291b42e2befd1f4b1b93456bad49c04a966e419a31722092fe9a2116   (23 bytes)
```

- **`objects/`** holds the files, each at `objects/<first 2>/<next 2>/<full
  hash>`. The name *is* the SHA-256 of the content; there is no index, no
  manifest, and no filename on disk. The two levels of prefix directories keep
  any one directory from growing to hundreds of thousands of entries.
- **`incoming/`** is where an upload streams while it is being hashed. The
  temporary file is flushed and fsynced, then atomically renamed onto its final
  path. A file left here is the debris of a crashed or rejected upload and is
  safe to delete when nothing is uploading.

The stored size equals the file size exactly: a 23-byte upload produced a
23-byte object. There is no container, no compression, and no encryption at
rest.

**The application creates `incoming/` and `objects/` when it starts, and tries them
out.** It stores a few bytes the way of an upload, reads them back, and removes
them. If any of that fails, it does not start. `/health` does the same each time it
is asked. A check that is cut off can leave a file with the ending `.check`, which is
safe to delete.

## Write-once, and what that means for you

The path is the hash, so the same bytes always land on the same path, and an
existing object is never rewritten. Two consequences, both verified:

**Identical files are stored once.** The same 23 bytes were attached to a punch
item and then to a maintenance order. Both attachments referenced the same
object id and the same hash, and the object count on disk stayed at 1. Each
attachment kept the filename declared with it, `ups-a-load-bank.txt` and
`copy-of-the-same-file.txt`, in the table `evidence_declarations`. The filename
is a property of an attachment and not of the content.

The row in `evidence_objects` also has a filename, a content type and a user:
those of the first upload of the bytes, on whichever site that was. The API does
not show them. Whoever queries the database directly should take the ones of the
attachment.

**The same file cannot be attached twice to one target:**

```
{"status":409,"error_code":"evidence.already_attached",
 "detail":"Evidence object 13e63262-… (sha256 866ebd9a…) is already attached to this maintenance order."}
```

There is no delete endpoint, anywhere. An attachment cannot be removed, an
object cannot be removed, and the database refuses to do it even from a direct
connection — see [Retention and legal
hold](16-retention-and-legal-hold.md).

## Downloads are verified, not just served

Every download re-hashes the stored bytes and compares them against the
recorded SHA-256 before anything is sent. A healthy download:

```
$ curl -D - -H "Authorization: Bearer $TOKEN" $API/evidence-objects/<id>/content
HTTP/1.1 200 OK
date: Sat, 02 Jan 2027 01:59:21 GMT
server: uvicorn
content-disposition: attachment; filename="ups-a-load-bank.txt"; filename*=UTF-8''ups-a-load-bank.txt
x-content-type-options: nosniff
content-length: 23
content-type: text/plain; charset=utf-8
vary: Origin
```

Overwriting the object on disk with different bytes and downloading again:

```
{"status":500,"error_code":"evidence.corrupted",
 "detail":"Evidence object 13e63262-… cannot be served: Evidence object 866ebd9a… failed
 verification: its content hashes to f41f3fa6…. The object is corrupted and will not be served."}
```

Deleting the object file instead:

```
{"status":500,"error_code":"evidence.corrupted",
 "detail":"Evidence object 13e63262-… cannot be served: Evidence object 866ebd9a… is missing from the store."}
```

And with the original bytes restored, the download answered `200` again with
the identical content. Three things follow for an administrator:

1. **`500 evidence.corrupted` is a storage alarm, not a bug report.** It means
   the bytes on disk are not the bytes that were uploaded, or are gone. Causes,
   in the order worth checking: an incomplete restore, `CFM_EVIDENCE_DIR`
   pointing at the wrong directory, a filesystem or disk fault, someone editing
   files in the store.
2. **The metadata endpoint keeps working while the content fails.** Verified:
   `GET /evidence-objects/{id}` returned `200` with the hash, size, filename,
   and uploader for an object whose content was corrupt. The record of *what*
   was attached survives losing the bytes — which is the honest outcome, and
   worth telling the auditor.
3. **Recovery is possible if the bytes exist anywhere else.** The object path
   is a pure function of the content, so restoring the file from a backup to
   the same path makes the download work again with nothing else touched.

## Comparing the store with the database

`cfm check-evidence` takes each stored file that the database records and looks for it
in the evidence directory. It changes nothing in either, and it can run while the
service does. On a healthy installation:

```
$ cfm check-evidence
3 files recorded: 3 found, 0 missing, 0 damaged, 0 unreadable. 0 files unrecorded, 0 unexpected. Only sizes were compared: see --read.
```

With `--read` it also reads each file and compares its hash, as a download does. Allow
the time that reading the whole store takes. Here one file had been deleted, a byte had
been added to another, and an upload had been cut off:

```
$ cfm check-evidence --read
missing 18b9fb5a…f4c37f7a: punch item 88ce5ae4-4300-4ef2-9f06-549292304214
damaged d5f51786…652cbd2a (35 bytes in place of 34): maintenance order aa6717df-6cc9-475e-b5b0-b40e53460896
unexpected incoming/7d1c.part (5 bytes)
3 files recorded: 1 found, 1 missing, 1 damaged, 0 unreadable. 0 files unrecorded, 1 unexpected. The content was read.
```

The hashes are shortened here. A line about a recorded file ends with the records that
the file is evidence of. The exit status is 1 if a recorded file is missing, damaged or
unreadable, and 0 otherwise, so a scheduled job can call somebody.

| Line | What it means | What to do |
|------|---------------|------------|
| `missing` | The database records the file, and it is not in the store | Copy it back from a backup, to the same path. Until then its downloads answer `500 evidence.corrupted` |
| `damaged` | The file has another size, or with `--read` another content | The same |
| `unreadable` | The file is there, and reading it failed. The line gives the reason | Usually the permissions of the service account |
| `unrecorded` | A file at the place of its hash that no row names | Nothing. An upload leaves one when the service stops before the row is written, and so does a store that is newer than the database. The same content uploaded again uses it |
| `unexpected` | Any other file: the part of an upload that was cut off, or a file that something else put there | Look at it. The command removes nothing |

Without `--read`, a file of the right size and another content passes. The part of an
upload is listed once nothing has written to it for a minute, so an upload under way is
not reported.

## Permissions

The application needs to create directories and files under
`CFM_EVIDENCE_DIR`, and to read them back. Nothing else needs access.

- Give the directory to the service account, and nobody else write access.
- Do not put it on a share where other software prunes, deduplicates, or
  rewrites files. Anything that alters an object's bytes turns it into a
  permanent `500`.
- Backup readers need read access only.

## When the directory cannot be used

**The application does not start.** Its last line says which directory and why. Here
the service may not write to it, and then the path is a file:

```
cfm.evidence.EvidenceStoreError: The evidence directory …/evidence (CFM_EVIDENCE_DIR) cannot be used: Access is denied: …/evidence/objects.
cfm.evidence.EvidenceStoreError: The evidence directory …/evidence.txt (CFM_EVIDENCE_DIR) cannot be used: Cannot create a file when that file already exists: …/evidence.txt.
```

**Nor does it start with an empty directory if the database records stored files.**
That is what a misspelled path, a volume that is not mounted, and a restore of the
database alone look like:

```
cfm.evidence.EvidenceStoreError: The evidence directory …/evidence (CFM_EVIDENCE_DIR) cannot be used: it holds no files, and the database records stored files. Look for a wrong path, a volume that is not mounted, or a restore without the evidence. If the files are lost, create …/evidence/objects to start without them.
```

If the files really are lost, create the `objects` directory by hand. The
application starts then, and each download of a lost file answers
`500 evidence.corrupted`.

**While the application runs, `/health` and the uploads answer `503`** as long as the
directory cannot be used:

```
{"status":503,"error_code":"evidence.store_unavailable",
 "detail":"The evidence directory cannot take a file and give it back. The log of the service says why."}
```

The reason is in the log of the service and not in the answer, because `/health`
answers anybody. When the volume of the store goes away, an upload is refused and
nothing is written to the disk below the mount point. Once the directory works again,
so do both, without a restart.

`/health` also answers `503` when the volume has less room than one upload can have,
`CFM_EVIDENCE_MAX_MB`. Smaller files may still fit, and the application still starts.

## Upload size and what enforces it

`CFM_EVIDENCE_MAX_MB` (default 25) caps one file. Two guards enforce it:

- The request body is rejected before multipart parsing when it exceeds the cap
  plus one mebibyte of framing. Verified with `CFM_EVIDENCE_MAX_MB=1` and a
  3 MiB file:

  ```
  {"status":413,"error_code":"evidence.request_too_large",
   "detail":"The request body exceeds the evidence upload limit of 2097152 bytes
   (the configured file cap plus multipart framing)."}
  ```

  The `incoming/` directory was empty afterwards — the rejection leaves no
  debris.
- The exact per-file cap is enforced while hashing. Verified with the same
  1 MiB cap and a 1.5 MiB file — large enough for the file cap, small enough to
  get past the body cap:

  ```
  {"status":413,"error_code":"evidence.file_too_large",
   "detail":"Evidence file 'between.bin' exceeds the upload limit of 1048576 bytes."}
  ```

  `incoming/` was empty afterwards here too: a partial upload is removed when
  the write is abandoned.

A file just under the cap uploaded normally in the same run. Raising the cap
raises two costs deliberately: the disk it consumes, and the memory a download
buffers, because verification reads the whole object before serving it.

## Sizing the disk

Storage is dominated by the files people attach, and the only mechanism that
reduces it is deduplication of byte-identical content.

```
disk ≈ (attachments per month) × (average file size) × (months retained)
```

with **no upper bound built in**: nothing expires, nothing is deleted, and
`CFM_EVIDENCE_MAX_MB` bounds a single file, not the total. A crew attaching 40
files a month averaging 3 MB accumulates about 1.4 GB per year, and keeps
accumulating, because retention has no mechanism yet
([Retention and legal hold](16-retention-and-legal-hold.md)).

Two practical notes:

- **Orphaned objects are possible and harmless.** A crash between writing the
  bytes and committing the row leaves an object no row references. It is
  invisible to the API and will be reused if the same content is uploaded
  again. There is no garbage collection, and writing one is not safe without
  knowing what the rows reference. `cfm check-evidence` lists them as
  `unrecorded`.
- **Monitor free space on the evidence volume.** A full disk was not simulated
  here, but it fails on the same code path that produced the permission error
  above, so expect the same unstructured `500` with the operating system's
  error in the log.

## Moving the store

The store has no absolute paths inside it: object paths are relative to the
root, and the database records hashes, not paths. Moving it is therefore a copy
and a setting change:

1. Stop the service.
2. Copy the directory, preserving the tree under `objects/`.
3. Point `CFM_EVIDENCE_DIR` at the new location.
4. Start the service and download one known object to confirm, or run
   `cfm check-evidence --read` for all of them.

Step 4 is not optional: a wrong path produces exactly the same `500
evidence.corrupted` as a corrupted file, and you want to learn that now rather
than during an audit.

---

[← Token lifecycle](06-token-lifecycle.md) · [Guide index](README.md) · [Next: The web interface →](08-web-interface.md)
