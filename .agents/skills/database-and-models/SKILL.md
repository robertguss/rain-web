---
name: database-and-models
description: Configure SQLite WAL connections, write forward-only migrations, build fluent queries, eager-load relations without N+1 queries, and serialize concurrent writes via linear FIFO WriteGuard over Cown(WriteTicket) in rain-web.
---

# Database, Models & WAL Concurrency in `rain-web`

## Parallel WAL Reads + Linear FIFO `WriteGuard` Writes

`Server.serve` allocates a shared `Cown(WriteTicket)` FIFO ticket lock outside the fiber `scope` and opens one lock-free SQLite WAL `Db` per keep-alive connection fiber:

- **Reads (`GET`):** Query `read db` directly with zero locking across all worker CPU cores.
- **Writes (`POST`/`PUT`/`DELETE`):** Acquire the compile-time linear `WriteGuard` via `with wg = Db.lock_write(write_gate) { ... } close Db.unlock_write(take wg)` and run the write inside `Sqlite.begin_immediate` + `errdefer Sqlite.rollback(take tx)`. Because `Db.lock_write` performs only pure-memory ticket synchronization inside `when` (`R606`/`R607` clean) and `WriteGuard` is `linear` (`R201`), every writer gets strict FIFO bounded-wait fairness with zero leaked locks and zero `SQLITE_BUSY` backoff stalls.

## Forward-Only Migrations & Query Builder

- Put DDL statements in `List(Migration)` and run `Db.run_migrations(read db, read ms)`. Each migration runs inside `begin_immediate` + `errdefer Sqlite.rollback(take tx)` and records its name in the `migrations` table.
- Use `Db.table`, `Db.select_col`, `Db.where_int`, `Db.where_in_ints`, `Db.order_by_desc`, `Db.limit`, `Db.to_sql`, and `Db.bind_all` for parameterized SQL construction without string interpolation.
- Avoid N+1 queries by batching parent/child IDs with `Db.where_in_ints` into `Map(Int, User)` and `Map(Int, List(Comment))`.
