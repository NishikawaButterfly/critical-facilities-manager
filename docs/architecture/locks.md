# Locks

A check that reads the database and a write that depends on it have to be one
decision. Otherwise two requests at the same moment both read what was true
before the other wrote, and both write. The services take a lock before the
check and hold it until the commit. The functions are in
[`cfm/services/locks.py`](../../src/cfm/services/locks.py).

## How to lock

- `lock_row(..., exclusive=True)` is for a request that changes the row. It
  returns the row as the last commit left it. Decide on that, and not on what
  the request read before.
- `lock_row(..., exclusive=False)` is for a request that refers to the row or
  relies on what it says. Many requests can hold it at once. It holds back the
  exclusive lock and nothing else, so a change that others rely on has to take
  the exclusive one.
- `lock_rows` is for a check on rows that the request does not write. Requests
  that must not pass the check together need a row in common to lock.

On PostgreSQL these are `SELECT ... FOR UPDATE` and `FOR KEY SHARE`
([Explicit Locking](https://www.postgresql.org/docs/16/explicit-locking.html)).
They count on the default isolation level, read committed: a statement that
waited for a lock then reads what was committed meanwhile.

SQLite has no row locks. There both functions first take the write lock of the
whole database, so any two of these requests run one after the other.

## The order

A request that needs several locks takes them in this order. Two requests then
cannot each hold what the other waits for.

1. Users, by id
2. Assets, by id
3. Locations
4. Records: the maintenance order, then the procedure, then any other: a work
   permit, an incident, a commissioning test or a punch item
5. Constraints, by id
6. What hangs on one of the above: site grants, tokens, evidence objects

PostgreSQL also takes a shared lock on each row that a new row refers to, so the
order counts for inserts too. Some inserts are out of order: a permit, a
corrective order, the punch item of a test, or a test that names a procedure
locks its site after the record it comes from or names. That is safe. A request
that deletes a location waits for nothing else once it has locked it. One that
gives a location another code can wait for a request that takes the same code,
and that one waits for nothing more.

## What the requests lock

| Request | Locks, in order | So that |
|---------|-----------------|---------|
| Change the status of an asset, order, incident, commissioning test, punch item, procedure or token; close, revoke, withdraw or decline a permit | The row, exclusively | The status it checks is the one it replaces |
| Edit or move an asset | The asset, exclusively; its new location, shared | Nobody opens work on it while it moves |
| Open an order, incident, commissioning test or punch item | The asset or location it names, shared | That does not move or disappear meanwhile, and an asset does not enter service while a blocking punch item is raised on it |
| Create an asset, or a location under another | The location it goes into, shared | That is not deleted meanwhile |
| Rename a location | The location, exclusively | It is not deleted meanwhile, and the audit entry starts from what the last rename left |
| Delete a location | The location, exclusively | It waits for requests that are adding a reference to it |
| Edit an order or a procedure; start a new version of a procedure; attach a note or a file to a record | The order, procedure or record, exclusively | Its status still allows it, and a procedure gets one successor |
| Open the corrective order of an incident, or the punch item of a failed test | The asset, shared; the incident or the test, exclusively | The link is made once |
| Start an order | Its asset, shared; the order, exclusively; its issued permits, exclusively; the active `mutual_exclusive_maintenance` constraints of the asset, exclusively | The permit is still issued when the work starts; two starts on two members of a constraint meet at the constraint |
| Create a constraint | Its assets, exclusively | It waits for a start on one of them, and later starts see it |
| Retire a constraint | Its assets, shared; the constraint, exclusively | No member moves to another site meanwhile |
| Request a permit, or create a commissioning test | The order or the asset, shared; the procedure, shared | The order does not end, and the procedure is not retired, meanwhile |
| Issue a permit | The order, shared; the procedure, shared; the permit, exclusively | Neither the order ends nor the procedure is retired meanwhile |
| Deactivate a user | That user and all active administrators, exclusively | Two administrators who deactivate each other meet, and one stays |
| Create a token | The user, shared | The user is not deactivated meanwhile |
| Create a site grant | The user, exclusively; the site, shared | The user is active and gets each grant once |
| Delete a site grant | The grant, exclusively | It is deleted, and recorded, once |

The lock of a rename does not say whether the new code is free. That is decided as
[below](#unique-values).

A constraint gets its members when it is created and no others later, so there
is no case of a member that joins during a start.

The witness named in a result is not locked. If the witness is deactivated at the
same moment, the result counts as the earlier of the two.

`tests/test_status_decisions.py` looks for the service functions that change a
status and fails on one that it has no case for.

## Unique values

A tag, a location code or a username that is free has no row to lock. There the
unique key of the database decides, and
[`flush_unique`](../../src/cfm/services/unique_keys.py) gives the request that
loses the `409` of the check. A unique key does not compare nulls, so the codes
of the sites, which have no parent, have a partial unique index of their own.
