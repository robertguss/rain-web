# `rain-web`

**A Laravel-idiomatic, compile-time capability-confined full-stack web framework for [Rain](https://github.com/robertguss/rain) (`v0.13+`).**

`rain-web` brings Laravel's conventions — domain-first routing, middleware groups, declarative validation with structured `422` errors, encrypted cookie sessions, CSRF protection, fluent SQLite WAL queries, forward-only migrations, authorization policies, and Inertia v3 — to Rain's native C17 AOT compiler, deterministic linear ownership, and VOPR simulation testing, with **zero reflection, zero proc-macros, zero garbage collection, and zero external runtime services**.

> **Status:** Pre-1.0 (`v0.1.0`). SQLite WAL first; APIs may evolve between `0.x` releases.

## Why `rain-web`?

- **Compile-time capability confinement (`R501`):** Every route handler has the static non-capturing signature `fn(read Request, read AppConfig, read Db, Cown(WriteTicket), read SecretKey) -> Result(Response, WebError) with Ffi + Entropy + Clock + CownSync`. A compromised handler or dependency **cannot compile** if it touches `Files`, `Process`, `Env`, or outbound `Net`.
- **Linear FIFO SQLite WAL concurrency (`WriteGuard`):** `Server.serve` gives each keep-alive fiber its own lock-free SQLite WAL connection for parallel reads across all CPU cores, while writes serialize through a compile-time `linear struct WriteGuard` backed by a pure-memory `Cown(WriteTicket)` FIFO ticket lock (`Db.lock_write` / `Db.unlock_write`). The compiler statically proves (`R201`) that no error or early return can leak the write lock, cutting `POST /api/articles` (`201`, `c=16`) `p99` write latency by `6.2×` (`38.2 ms` -> `6.13 ms`).
- **Full middleware & security defaults:** Built-in CORS preflight (`OPTIONS 204`) and response headers, constant-time Web CSRF verification (`419 Page Expired` + `XSRF-TOKEN` cookie), security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: strict-origin-when-cross-origin`), and BearSSL constant-time AES-256-GCM encrypted cookie sessions with linear zeroized `SecretKey`.
- **Deterministic VOPR fault testing:** Run the entire HTTP + SQLite + AES-256-GCM + CSRF stack under `rain sim --faults oom,clock --seeds 100` and verify `0` memory leaks, `0` leaked statements/keys, and `0` uncaught panics across 100 deterministic fault seeds.
- **Bundled AI agent skills:** Ships `.agents/skills/` covering routing, models/WAL concurrency, validation/security middleware, and VOPR testing so coding agents produce idiomatic `rain-web` apps immediately.

## Architecture

| Module | File | Responsibility |
| --- | --- | --- |
| `rain_web.Web` | [`src/web.rain`](src/web.rain) | Segment-trie + O(1) static-map `Router`, `Request`, `Response`, `WriteTicket`, `AppConfig`, `CorsConfig`, `Inertia` v3 (`X-Inertia`, `Vary: X-Inertia`, `409` asset-version reload) |
| `rain_web.Middleware` | [`src/middleware.rain`](src/middleware.rain) | Security headers, CORS preflight & origin headers, constant-time Web CSRF (`slice_ct_eq`, `419 Page Expired`) |
| `rain_web.Session` | [`src/session.rain`](src/session.rain) | BearSSL AES-256-GCM AEAD `laravel_session` cookies, automatic 20-byte hex `_token`, `XSRF-TOKEN` cookie, `Session.authorize` |
| `rain_web.Validation` | [`src/validation.rain`](src/validation.rain) | Declarative Laravel rules (`required`, `min`, `max`, `alpha_dash`, `email`, `url`, `in`, `each`, nested fields), structured `422` JSON, `application/x-www-form-urlencoded` parser |
| `rain_web.Db` | [`src/db.rain`](src/db.rain) | SQLite WAL opener (`journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout=5000`), linear FIFO `WriteGuard`, forward-only transactional `Migration` runner, fluent `QueryBuilder`, `PageMeta` |
| `rain_web.Server` | [`src/server.rain`](src/server.rain) | Full Web/API middleware kernel, concurrent M:N `Evented` fiber HTTP/1.1 keep-alive server, in-process `Server.dispatch` test harness |

## Quickstart

Add `rain_web`, `rain_sqlite`, and `rain_crypto` to your `rain.toml` (see [`examples/laravel_bench/rain.toml.example`](examples/laravel_bench/rain.toml.example)):

```toml
[package]
name = "my_app"
version = "0.1.0"
entry = "src/main.rain"

[dependencies]
rain_web = { git = "https://github.com/robertguss/rain-web.git", rev = "<commit-sha>" }
rain_sqlite = { git = "https://github.com/robertguss/rain-sqlite.git", rev = "b8b672acbc2ace23d3d87e4edda8317ee1bea0f7" }
rain_crypto = { git = "https://github.com/robertguss/rain-crypto.git", rev = "09c3a286458e4f89e291773e9437602316175563" }
```

Write a capability-confined handler with linear FIFO WAL serialization:

```rain
pub fn store(
    req: read Request,
    cfg: read AppConfig,
    db: read Db,
    write_gate: Cown(WriteTicket),
    key: read SecretKey
) -> Result(Response, WebError) with Ffi, Entropy, Clock {
    let bsl = try bytes_slice(read req.body, 0, bytes_len(read req.body)) else WebError.BadRequest
    let input = try Json.from_json(CreateArticleInput, bsl) else WebError.BadRequest
    let v = try validate_create_input(read input)
    if Validation.fails(read v) {
        return Validation.to_422_response(read v)
    }
    with wg = Db.lock_write(write_gate) {
        let created = try ArticleModel.create(read db, 1, read input.title, read input.slug, read input.body, input.votes, input.published)
        let body = try Json.to_json(read created) else WebError.Internal(23)
        return Web.json_bytes_status(201, read body)
    } close Db.unlock_write(take wg)
}
```

See the complete 100+-route reference application in [`examples/laravel_bench/`](examples/laravel_bench/).

## Benchmarks vs. Laravel Go & Laravel Rust

Head-to-head interleaved 3-way benchmarks against Taylor Otwell's official **Laravel Go (`0.5.0`)** and **Laravel Rust (`0.5.0`, `mimalloc` + `rusqlite` + Axum + Tokio)** on the exact same 100+-route Articles/Comments/Users + Auth/AES-256-GCM Session + Inertia v3 + SQLite WAL application (`8 vCPU AMD EPYC 9554P`, Linux `x86_64`, `0` errors across every run, full CORS + CSRF + security headers active on all three frameworks).

Full methodology, SQLite pragma parity, and fairness disclosures are in [`benchmarks/README.md`](benchmarks/README.md).

### Live HTTP/1.1 Loopback Throughput & Tail Latency (`c=32`, `c=16` on `POST 201`)

| Scenario | `rain-web` (`req/s`) | Laravel Rust (`req/s`) | Laravel Go (`req/s`) | `rain-web` `p50` / `p99` | Rust `p50` / `p99` | Go `p50` / `p99` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET /api/ping` | **266,815** (`1.98×` Rust, `2.73×` Go) | 134,782 | 97,724 | `76 µs` / `751 µs` | `202 µs` / **`736 µs`** | `197 µs` / `2.02 ms` |
| `GET /api/orgs/laravel/articles/42` | **280,682** (`2.00×` Rust, `3.10×` Go) | 140,413 | 90,500 | `62 µs` / `746 µs` | `196 µs` / **`735 µs`** | `212 µs` / `2.13 ms` |
| `GET /web-ping` (AEAD session + headers) | **201,254** (`3.04×` Rust, `4.39×` Go) | 66,201 | 45,883 | **`101 µs`** / **`996 µs`** | `444 µs` / `1.42 ms` | `423 µs` / `3.99 ms` |
| `GET /dashboard` (Auth + Policy + Inertia v3) | **132,786** (`3.01×` Rust, `5.53×` Go) | 44,122 | 24,017 | **`208 µs`** / **`912 µs`** | `673 µs` / `2.00 ms` | `891 µs` / `6.91 ms` |
| `GET /api/articles/1` (SQLite WAL read) | **187,512** (`2.26×` Rust, `4.92×` Go) | 82,802 | 38,088 | **`141 µs`** / **`688 µs`** | `345 µs` / `1.21 ms` | `590 µs` / `4.44 ms` |
| `GET /api/articles` (10 + authors + 30 comments) | **56,009** (`3.34×` Rust, `6.22×` Go) | 16,758 | 9,012 | **`503 µs`** / **`1.66 ms`** | `1.79 ms` / `3.84 ms` | `3.19 ms` / `9.35 ms` |
| `POST /api/articles` `422` (14-rule validation) | **240,718** (`4.40×` Rust, `9.69×` Go) | 54,752 | 24,835 | **`87 µs`** / **`684 µs`** | `556 µs` / `1.49 ms` | `740 µs` / `7.27 ms` |
| `POST /api/articles` `201` (SQLite WAL write, `c=16`) | **12,550** (`1.37×` Rust, `1.99×` Go) | 9,170 | 6,294 | `1.00 ms` / **`6.13 ms`** | **`833 µs`** / `19.11 ms` | `1.17 ms` / `33.90 ms` |

### Footprint, Cold Start & Build Loop

| Metric | `rain-web` | Laravel Rust (`0.5.0`) | Laravel Go (`0.5.0`) |
| --- | ---: | ---: | ---: |
| Stripped binary size | **2.36 MB** (`13.1×` smaller than Rust, `15.4×` than Go) | 30.87 MB | 36.24 MB |
| Wake-from-zero to HTTP 200 (7-run median) | **3.66 ms** (`2.6×` faster than Rust, `3.9×` than Go) | 9.65 ms | 14.24 ms |
| Idle RSS | **5.0 MB** (`5,120 KiB`) | 23.0 MB (`23,504 KiB`) | 28.0 MB (`28,632 KiB`) |
| Peak load RSS (`VmHWM`) | **16.0 MB** (`16,380 KiB`) | 47.05 MB (`48,184 KiB`) | 52.44 MB (`53,696 KiB`) |
| Warm 1-line edit -> release binary (3-run median) | **1.79 s** (`541 ms` `rain check`) | 6.35 s | 1.82 s |
| Cold release build (empty cache) | 39.6 s | 102.3 s | **23.4 s** |
| In-repo build artifacts (`target/`) | **0 MB** (`~/.cache/rain`) | 970.5 MB | **0 MB** |

### Honest Caveats

- **SQLite driver difference in Go:** Laravel Go's built-in SQLite driver uses `modernc.org/sqlite` (pure-Go CGo-free transpiled SQLite), while Laravel Rust (`rusqlite`) and `rain-web` (`rain-sqlite` SQLite 3.55.0) both link native C SQLite.
- **Feature breadth:** Laravel Go and Laravel Rust ship OpenTelemetry tracing spans, Postgres/MySQL/Redis/SQS/S3 drivers, queues, schedulers, and Vite SSR out of the box. `rain-web` `v0.1.0` intentionally focuses on the SQLite WAL + Inertia v3 + JSON API core.
- **Ergonomics trade-off:** Laravel Rust uses proc-macros (`#[derive(Model)]`, `#[laravel::query]`) and Laravel Go uses struct-tag reflection; `rain-web` keeps explicit typed SQL bindings and compiler-intrinsic `derive(Clone, Json)` for fast compiles, zero magic, and static capability/memory proofs.

## Verification

Run the full 6-gate verification suite locally:

```bash
python3 -B tests/run_tests.py
```

Gates verified on every CI run (`ubuntu-latest` + `macos-latest`):
1. Zero code comments across all source files + `rain format --check --forbid-comments` + core typecheck.
2. External consumer `rain lock` + `rain audit` (`AUDIT OK`, `0` panic sites, `pinned_ok=true`).
3. ASan + UBSan + `RAIN_CHECK_LEAKS=1` feature test suite (CORS preflight `204`, security headers, CSRF `419` & `200`, Inertia v3 + `409`, `422` validation, `201` write + readback).
4. Negative compile-time `R501` capability-confinement gate rejecting a rogue `Files`-accessing route handler.
5. 100/100-seed deterministic VOPR `rain sim --faults oom,clock` soak (`0` leaks).
6. Live loopback HTTP/1.1 release binary integration test.

## License

MIT — see [`LICENSE`](LICENSE).
