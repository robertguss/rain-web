# AGENTS.md

Working guidelines for AI coding agents building with or contributing to `rain-web`.

## Architecture

`rain-web` is a Laravel-idiomatic, zero-reflection, zero-proc-macro full-stack web framework for Rain (`v0.13+`) built directly on `std.Http`, `rain-sqlite` (bundled SQLite 3.55.0), and `rain-crypto` (Monocypher + BearSSL constant-time AES-256-GCM).

### Framework Modules (`src/`)

- `src/web.rain` (`module Web`) — Segment-trie + zero-alloc static-map `Router`, `Request`, `Response`, `AppConfig`, `CorsConfig`, `Inertia` v3 wire protocol (`X-Inertia`, `Vary: X-Inertia`, `409` version mismatch).
- `src/middleware.rain` (`module Middleware`) — Security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`), CORS preflight & origin matching, and Web CSRF constant-time verification (`419 Page Expired`).
- `src/session.rain` (`module Session`) — BearSSL AES-256-GCM AEAD encrypted cookie sessions, automatic CSRF `_token` lifecycle, `XSRF-TOKEN` cookie, and typed `Session.authorize` policies.
- `src/validation.rain` (`module Validation`) — Declarative Laravel rules engine (`required`, `min`, `max`, `alpha_dash`, `email`, `url`, `in`, `each`, nested fields), structured `422` JSON formatter, and `application/x-www-form-urlencoded` parser.
- `src/db.rain` (`module Db`) — SQLite WAL opener (`journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout=5000`), compile-time linear FIFO `WriteGuard` over `Cown(WriteTicket)`, transactional forward-only `Migration` runner, fluent `QueryBuilder`, and `PageMeta` pagination.
- `src/server.rain` (`module Server`) — Full Web/API middleware kernel, concurrent M:N `Evented` fiber HTTP/1.1 keep-alive server with a shared `Cown(WriteTicket)` FIFO WAL write serializer + lock-free per-fiber WAL readers, and in-process `TestClient`.

## Conventions

- **Zero code comments** in `.rain`, `.py`, `.go`, and `.rs` files (`rain format --check --forbid-comments`).
- **Capability confinement:** Route handlers use `fn(read Request, read AppConfig, read Db, Cown(WriteTicket), read SecretKey) -> Result(Response, WebError) with Ffi + Entropy + Clock + CownSync`. Handlers cannot access `Files`, `Process`, `Env`, or outbound `Net` (`R501` compile-time error).
- **WAL concurrency:** Read queries use `read db` (per-fiber lock-free WAL connection); write queries acquire a linear FIFO `WriteGuard` via `with wg = Db.lock_write(write_gate) { ... } close Db.unlock_write(take wg)` to eliminate SQLite `SQLITE_BUSY` retry stalls and guarantee bounded-wait tail latency with compile-time unlock enforcement (`R201`).
- **Skills:** Load the relevant guide under `.agents/skills/` before editing routes, models, validation, security middleware, or VOPR tests.

## Verification

```bash
python3 -B tests/run_tests.py
```
