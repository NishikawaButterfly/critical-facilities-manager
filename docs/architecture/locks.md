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

1. Assets, by id
2. Locations
3. Records: the maintenance order, then the procedure, then any other, such
   as a work permit
4. Constraints, by id

PostgreSQL also takes a shared lock on each row that a new row refers to, so the
order counts for inserts too.

## What the maintenance rules lock

| Request | Locks, in order | So that |
|---------|-----------------|---------|
| Edit, schedule, complete or cancel an order | The order, exclusively | The status it checks is the one it replaces |
| Start an order | Its asset, shared; the order, exclusively; the active `mutual_exclusive_maintenance` constraints of the asset, exclusively | Two starts on two members of a constraint meet at the constraint |
| Create a constraint | Its assets, exclusively | It waits for a start on one of them, and later starts see it |
| Retire a constraint | Its assets, shared; its own row when it is written | No member moves to another site meanwhile |
| Request a permit | The order, shared | The order does not end meanwhile |
| Issue a permit | The order, shared; the procedure, shared | Neither the order ends nor the procedure is retired meanwhile |
| Retire a procedure | The procedure, exclusively | It waits for permits that are being issued under it |

A constraint gets its members when it is created and no others later, so there
is no case of a member that joins during a start.

The other changes of status do not lock their own row yet
([#74](https://github.com/NishikawaButterfly/critical-facilities-manager/issues/74)).
