# 3. Roles and permissions

[← Getting started](02-getting-started.md) · [Manual index](README.md) · [Next: Sites and locations →](04-sites-and-locations.md)

Permission in this system has two independent halves:

- **Your role** says *what kind of thing* you may do.
- **Your site grants** say *where* you may do it.

Both must allow an operation, and both apply to reading as well as to writing.
Your role decides whether you may read at all; your grants decide which sites'
records you read.

## The three roles

| Role | May read | May run workflow operations | May manage users, tokens, and grants |
|------|:--------:|:---------------------------:|:------------------------------------:|
| `viewer` | yes | no | no |
| `engineer` | yes | yes | no |
| `admin` | yes | yes | yes |

"May read" in that table means *may read within your grants*. No role, `admin`
included, reads a site it holds no grant on — an administrator who needs the
whole estate holds an installation-wide grant, which is the default every new
account gets.

That is a scoping rule, not a control over administrators. User, token and
grant administration stays installation-wide: any admin may change any
account's grants, including their own coverage, under the existing
administrative policy. So an admin whose grants cover one site reads one site
*until they change that* — and the trail records the change. Grants bound what
a token reaches; they are not a barrier against someone who may edit grants.

There is no fourth role, no per-object permission, and no way to grant one
engineer the right to approve procedures but not to issue permits. If you can
write at all, you can run every workflow operation your grants reach.

A role cannot be changed after the account is created. To move someone from
viewer to engineer, an administrator deactivates the account and creates a new
one — which is deliberate: the audit trail must stay readable, and a username
that meant "viewer" last year must not silently become something else.

### What a viewer sees

A viewer reads every kind of record — assets, orders, procedures, permits,
incidents, tests, punch items, evidence files, audit entries — on the sites
their grants cover, and nothing at all on the sites they do not. The audit
entries about users, tokens and grants are not among them: only
[administrators read those](14-audit-trail.md#what-you-see-of-the-trail). What a
viewer cannot do is change anything:

```
$ curl -X POST -H "Authorization: Bearer $VIEWER_TOKEN" -H "Content-Type: application/json" \
    -d '{"order_type":"preventive","asset_id":"4cd1ad3e-...","title":"x","due_date":"2026-12-01"}' \
    $API/maintenance-orders
{
  "title": "Permission denied",
  "status": 403,
  "detail": "Role 'viewer' may only read; POST requires an engineer or admin.",
  "error_code": "auth.forbidden"
}
```

The [order board](15-web-interface.md#order-board) recognises a viewer token and
offers no action buttons at all, with the reason stated:

> **This token may read but not write.** Its role is not engineer or admin, so
> the API would refuse every workflow action with 403. No actions are offered
> rather than offering ones that cannot succeed.

### What an engineer may do

Everything in chapters 4 to 14: locations, assets, orders, procedures, permits,
constraints, incidents, commissioning tests, punch items, evidence. Subject to
site grants, and subject to the four-eyes rules, which are not about roles —
two engineers are needed to approve a procedure or issue a permit, and an admin
is no substitute for the second engineer.

An engineer cannot manage accounts. The whole `/users` tree is closed to them:

```
$ curl -H "Authorization: Bearer $ENGINEER_TOKEN" $API/users
{
  "title": "Permission denied",
  "status": 403,
  "detail": "User and token management requires the admin role.",
  "error_code": "auth.forbidden"
}
```

### What an admin adds

Creating users, minting and revoking tokens, granting and removing site
access, and deactivating accounts. An admin also has every engineer power.

## Site grants: where your authority applies

Your role says you may act. Your grants say where. Every operation resolves the
site its target belongs to: a write requires a grant covering that site, and a
read only ever returns records on sites your grants cover.

How each object resolves to a site:

| Object | Site it belongs to |
|--------|--------------------|
| Location (building, floor, room) | Walk up the tree to the site above it |
| Asset | Recorded on the asset when it is created or moved |
| Maintenance order, incident, commissioning test | The one its asset was on when it was created |
| Work permit | The one of its order |
| Punch item | The one its asset or location was on when it was raised; from a failed test, the one of the test |
| Evidence upload | The site of whatever it attaches to |

An asset can move to another site. Its orders, permits, incidents, tests and
punch items cannot: each carries the site where it was recorded as `site_id`,
which never changes. So after a move, reading the asset and reading its earlier
work can take different grants. See
[Moving an asset](05-assets.md#moving-an-asset).

Three kinds of object belong to no single site — **sites themselves**,
**procedures**, and **constraints**. Writing those requires an
*installation-wide* grant, not a grant on any particular site. A procedure is
one document used across the estate; a constraint may span sites; creating or
deleting a site changes what "scoped" means, and the code of a renamed one is
checked against those of all the others. None of them can be owned by one site,
so none of them can be written with only a site-scoped grant.

Reading them is another matter:

- A **site** is read with a grant on it, like everything in it.
- A **procedure** is readable to any token, because the technician working
  under a permit has to be able to read the procedure it names.
- A **constraint** is readable to whoever can read at least one of the assets it
  binds, so the engineer whose order was refused by a constraint can read what
  refused it. One that binds only assets your grants do not cover answers like
  a constraint that does not exist, and no list or `total` counts it.

What is withheld from a constraint you can read is its **structured site-owned
part**: the member assets are listed only where your grants cover them, so you
do not receive the identifiers of the members on another site. Its **free text
is not withheld**: you read its `name` and `description` in full, and whoever
wrote them may have named the other site, its equipment, or its people in them
— nothing checks that, and nothing redacts it. The same is true of a
procedure's title and steps, for every token.

A **refusal** from a cross-site constraint follows the membership rule, not the
free-text one. When it blocks your order, the 409 always names the constraint,
because that is what makes the refusal actionable; it names the conflicting
order, its title and its asset only when you could have fetched that order
yourself. Work you cannot read is not described to you by a rejection either.
See
[Operational constraints](09-operational-constraints.md#when-the-blocking-order-is-on-a-site-you-cannot-read).

### The two grant kinds

| Grant | `site_id` | Covers |
|-------|-----------|--------|
| Installation-wide | `null` | Every site, present and future, plus the site-less objects above |
| Site | a site's id | That site and everything under it — buildings, floors, rooms, and all their assets and work |

A user may hold several grants. Holding an installation-wide grant makes every
site grant redundant.

### Watching it work

The examples below use a temporary engineer account with the login name
`contractor-temp`. It starts with the default installation-wide grant:

```
$ curl -H "Authorization: Bearer $ADMIN_TOKEN" $API/users/1592e418-.../site-grants
{
  "items": [
    {
      "id": "a18b3679-8146-45e9-8ba6-f41388a7a737",
      "user_id": "1592e418-cc75-4d75-a4cd-f47e89e2c416",
      "site_id": null,
      "scope": "installation",
      "created_at": "2026-08-13T18:22:42.040070Z"
    }
  ],
  "total": 1, "limit": 50, "offset": 0
}
```

With that grant, a write on the demo campus succeeds. Remove the grant:

```
$ curl -X DELETE -H "Authorization: Bearer $ADMIN_TOKEN" \
    $API/users/1592e418-.../site-grants/a18b3679-8146-45e9-8ba6-f41388a7a737
(204 No Content)
```

and the same write is refused — with the role untouched:

```
$ curl -X POST -H "Authorization: Bearer $CONTRACTOR_TOKEN" -H "Content-Type: application/json" \
    -d '{"asset_id":"c6713d06-...","severity":"low","title":"Scope demonstration incident"}' \
    $API/incidents
{
  "title": "Domain rule violated",
  "status": 422,
  "detail": "Asset c6713d06-... was not found.",
  "error_code": "incident.asset_not_found"
}
```

The answer says nothing about grants. It is the one that a made-up asset id
gets, so it does not confirm that the asset exists. A write on the asset
itself, such as a rename, answers 404 for the same reason.

Reads go the same way. With no grants, the inventory is not merely unwritable,
it is empty — and the count agrees, because the total describes what you may
read, not what exists:

```
$ curl -H "Authorization: Bearer $CONTRACTOR_TOKEN" "$API/assets?limit=1"
{"items":[], "total":0, "limit":1, "offset":0}
```

Asking for one of those assets by id gets the same answer a made-up id gets:

```
$ curl -H "Authorization: Bearer $CONTRACTOR_TOKEN" $API/assets/4cd1ad3e-...
{
  "title": "Resource not found",
  "status": 404,
  "detail": "Asset 4cd1ad3e-... was not found.",
  "error_code": "asset.not_found"
}
```

That is on purpose, and it is the point of the whole chapter: a record you have
no grant for must not be distinguishable from a record that does not exist. A
403 saying "that asset is on a site you cannot see" would confirm the asset —
and on a shared installation, the existence of another client's equipment is
itself something they are paying you not to disclose.

Grant the campus site only:

```
$ curl -X POST -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
    -d '{"site_id":"6eddaddd-e6cf-4ca8-bdf3-c9f1921587cf"}' \
    $API/users/1592e418-.../site-grants
{
  "id": "f0aca07c-e36d-4a6f-bf7e-b5bc6784b323",
  "user_id": "1592e418-cc75-4d75-a4cd-f47e89e2c416",
  "site_id": "6eddaddd-e6cf-4ca8-bdf3-c9f1921587cf",
  "scope": "site:6eddaddd-e6cf-4ca8-bdf3-c9f1921587cf",
  "created_at": "2026-08-13T18:23:09.101535Z"
}
```

The incident now succeeds, and so does the read: the campus inventory appears,
counted to the campus. Creating a procedure still does not work, because a
procedure belongs to no site:

```
{
  "status": 403,
  "detail": "User 'contractor-temp' holds no installation-wide grant; writing objects that belong to no single site requires one.",
  "error_code": "auth.scope_forbidden"
}
```

Note the error code: `auth.scope_forbidden`, not `auth.forbidden`. The two 403s
mean different things and call for different fixes — see
[Error messages explained](17-error-messages.md#403-refused).

Reading that same procedure works, as it must for anyone whose work refers to
it.

That is the whole mechanism.

### What the scope does not hide

Site scoping is a read boundary over site-owned domain records. It is not a
guarantee that a token cannot learn another site exists. Three things stay
outside it, and all of them are deliberate:

- **Free text that may name another site.** Procedure titles and steps are
  readable by every authenticated token, and a constraint's name and
  description by every token that can read one of its members. Either may name
  another site, its equipment or its people. No role restricts them and nothing
  redacts them.
- **Evidence declaration metadata.** When identical bytes are uploaded on two
  sites, the stored declaration is the one from the first upload. See
  [Evidence](13-evidence.md).
- **A constraint that spans two sites.** Starting an order that hidden work
  blocks is refused with a message that another member asset, on a site your
  grants do not cover, has an order in progress. It does not name the work. See
  [Operational constraints](09-operational-constraints.md#when-the-blocking-order-is-on-a-site-you-cannot-read).

So: reads and writes of site-owned records stop at the same line, and apart from
those three neither tells a token what it may not read. An administrator can
grant any site, whatever their own grants cover, so granting still tells them
whether a location exists. If your requirement is that an account must
not be able to learn that another site exists at all, this release does not
provide it — a separate installation does.

## Administration tasks

All of these require an admin token. **None of them has a screen** — the web
interface has no administration area whatsoever.

### Creating a user

```
$ curl -X POST -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
    -d '{"username":"contractor-temp","display_name":"Contractor Account","role":"engineer"}' \
    $API/users
{
  "id": "1592e418-cc75-4d75-a4cd-f47e89e2c416",
  "username": "contractor-temp",
  "display_name": "Contractor Account",
  "role": "engineer",
  "is_active": true,
  "created_at": "2026-08-13T18:22:42.035992Z",
  "updated_at": "2026-08-13T18:22:42.035996Z"
}
```

| Field | Rules |
|-------|-------|
| `username` | Required. Lowercase letters, digits, and inner hyphens; 1–64 characters. Must be unique, including against deactivated accounts. |
| `display_name` | Required, 1–255 characters. |
| `role` | Required: `viewer`, `engineer`, or `admin`. |
| `site_ids` | Optional list of site ids. Omit it for one installation-wide grant — the default. Supplying it creates one grant per site instead. |

Supplying `site_ids` at creation time is the tidiest way to scope somebody,
because the grants then appear inside the user's own "created" audit entry
rather than as separate entries.

Two refusals worth recognising:

```
{"status":422,"error_code":"api.validation_failed",
 "invalid_params":[{"name":"body.username",
                    "reason":"String should match pattern '^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$'"}]}

{"status":409,"error_code":"user.username_taken",
 "detail":"Username 'priya-eng' is already taken."}
```

### Minting a token

```
$ curl -X POST -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
    -d '{"label":"manual-demo"}' $API/users/1592e418-.../tokens
{
  "id": "ba20fb38-41d7-4a2f-92e6-700788f26990",
  "label": "manual-demo",
  "expires_at": null,
  "revoked": false,
  "created_at": "2026-08-13T18:22:51.367796Z",
  "token": "EXAMPLEtokenNOTREALdoNotUseThisValueAnywhere"
}
```

The `token` field appears in this one response and nowhere else, ever. Send it
to its owner over a channel you trust, and do not keep a copy.

`label` (required, 1–128 characters) is how you will tell one token from another
later — "laptop", "ci-pipeline", "handover-2026". `expires_at` is optional and
must be in the future; a naive timestamp is read as UTC.

```
{"status":422,"error_code":"api_token.expiry_not_future",
 "detail":"The token expiry must lie in the future."}
```

A user must be active to receive a token:

```
{"status":422,"error_code":"api_token.user_inactive",
 "detail":"User 'contractor-temp' is inactive; inactive users cannot receive tokens."}
```

### Listing and revoking tokens

`GET $API/users/{user_id}/tokens` lists a user's tokens as metadata only —
label, expiry, revoked flag, creation time. The secret is never in it.

```
$ curl -X POST -H "Authorization: Bearer $ADMIN_TOKEN" \
    $API/users/1592e418-.../tokens/ba20fb38-.../revoke
{
  "id": "ba20fb38-41d7-4a2f-92e6-700788f26990",
  "label": "manual-demo",
  "expires_at": null,
  "revoked": true,
  "created_at": "2026-08-13T18:22:51.367796Z"
}
```

Revocation is immediate and permanent — there is no un-revoke, and a second
attempt is refused with `api_token.already_revoked`. The revoked token now
behaves like any other bad token:

```
{"status":401,"error_code":"auth.invalid_token",
 "detail":"The API token is unknown, revoked, expired, or belongs to an inactive user."}
```

That single message covers unknown, revoked, expired, and inactive-user on
purpose: an attacker probing tokens learns nothing from it. It also means *you*
learn nothing from it — if a token stops working, ask an administrator to look
at the token list rather than guessing.

### Deactivating a user

```
$ curl -X POST -H "Authorization: Bearer $ADMIN_TOKEN" $API/users/1592e418-.../deactivate
{ ... "is_active": false ... }
```

Users are never deleted, so every username in the audit trail keeps resolving.
Deactivation stops all of the account's tokens working at once — they are not
individually revoked, but authentication rejects an inactive user's tokens.

The last active admin cannot be deactivated:

```
{"status":409,"error_code":"user.last_active_admin",
 "detail":"User 'rowan-admin' is the last active admin and cannot be deactivated."}
```

Create the replacement admin first.

### The first admin

A brand-new installation has no users, so nobody can call any endpoint. One
command-line script breaks that circle:

```
$ python scripts/bootstrap_admin.py rowan-admin --display-name "Rowan Ellis"
```

It creates one admin and prints one token, once, and refuses to run if the
database already has users. Everything after that is done through the API.

## Rate limiting

Failed authentications are counted per network source. After 10 failures within
60 seconds, that source is locked out for 5 minutes and every request from it —
including ones carrying a perfectly good token — is answered 429 until the
lockout expires. Requests without any credentials do not count. See
[Error messages explained](17-error-messages.md#429-rate-limited).

The three numbers are configurable per installation; the defaults are above.

---

[← Getting started](02-getting-started.md) · [Manual index](README.md) · [Next: Sites and locations →](04-sites-and-locations.md)
