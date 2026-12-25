# `rain-web` Benchmarks vs. Laravel Go & Laravel Rust

Reproducible 3-way benchmark harnesses comparing [`rain-web`](../) (`v0.1.0`) against Taylor Otwell's official **Laravel Go (`0.5.0`)** and **Laravel Rust (`0.5.0`)** on an identical 100+-route full-stack web application.

## Application Parity

All three apps ([`examples/laravel_bench/`](../examples/laravel_bench/), [`go-app/`](go-app/), and [`rust-app/`](rust-app/)) implement the same domain, middleware, database schema, and payloads:

- **100+ registered routes:** 86 synthetic API/Web routes + core static, constrained-param (`/api/orgs/{org}/articles/{article}`), API resource, Inertia v3 dashboard, and Web action routes.
- **Middleware parity:** All three run security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy`), CORS (`Access-Control-Allow-Origin`, preflight `OPTIONS 204`), Web CSRF verification (`419 Page Expired`), and AES-256-GCM encrypted `laravel_session` cookies on Web routes.
- **SQLite WAL pragma parity:** Every framework opens SQLite with identical settings:
  - `PRAGMA journal_mode=WAL;`
  - `PRAGMA synchronous=NORMAL;` (explicitly configured via `?_pragma=synchronous(1)` in [`go-app/main.go`](go-app/main.go) because Laravel Go's default SQLite DSN uses `synchronous=FULL`; Laravel Rust defaults to `NORMAL`)
  - `PRAGMA foreign_keys=ON;`
  - `PRAGMA busy_timeout=5000;`
- **Schema & seeding:** 3 tables (`users`, `articles`, `comments`), 100 seeded articles, and 3 comments attached to each of the 10 latest articles so `GET /api/articles` (`ORDER BY id DESC LIMIT 10`) returns 10 articles + authors + 30 comments across 3 eager-loaded SQL queries.
- **Load generator:** Compiled Go HTTP/1.1 keep-alive load generator ([`loadgen/main.go`](loadgen/main.go)) verifying expected HTTP status codes on every response (`0` errors required).

## Hardware & Toolchains

Measured on an 8-vCPU `AMD EPYC 9554P` Linux `x86_64` host (31 GiB RAM):
- **Rain:** `rain` (`v0.13+` C17 AOT release build, `rain-sqlite v0.1.0` SQLite `3.55.0`, `rain-crypto v0.1.0` BearSSL AES-256-GCM)
- **Laravel Rust:** `laravel-rust` `0.5.0` (`rev 8b586744`), `rustc 1.100.0`, `mimalloc`, `rusqlite`, `axum 0.8`, `tokio`
- **Laravel Go:** `go.laravel.com` `v0.5.0` (`rev 083634b4`), `go 1.27.4`, `modernc.org/sqlite`

## In-Process Hotpath (`µs/op`, lower is better, 3 interleaved rounds)

| Workload | `rain-web` (`µs/op`) | Laravel Rust (`µs/op`) | Laravel Go (`µs/op`) | Speedup vs. Rust / Go |
| --- | ---: | ---: | ---: | ---: |
| `routing_static_json` (100k) | **0.57** | 5.17 | 12.27 | `9.1×` / `21.5×` |
| `routing_param_constrained` (100k) | **0.89** | 5.77 | 12.76 | `6.5×` / `14.3×` |
| `web_session_ping` (20k) | **5.80** | 26.10 | 31.00 | `4.5×` / `5.3×` |
| `web_inertia_dashboard` (15k) | **12.20** | 89.07 | 94.93 | `7.3×` / `7.8×` |
| `e2e_article_show` (30k) | **5.30** | 37.70 | 53.03 | `7.1×` / `10.0×` |
| `e2e_article_list_relations` (3k) | **69.00** | 149.33 | 312.33 | `2.2×` / `4.5×` |
| `e2e_article_paginate` (5k) | **29.00** | 88.20 | 161.60 | `3.0×` / `5.6×` |
| `e2e_article_create_invalid` `422` (20k) | **4.35** | 40.00 | 84.40 | `9.2×` / `19.4×` |
| `e2e_validate_form_valid` `204` (20k) | **4.55** | 32.05 | 61.05 | `7.0×` / `13.4×` |
| `e2e_article_create_valid` `201` (5k) | **11.20** | 107.80 | 189.80 | `9.6×` / `16.9×` |

## Impact of Linear FIFO `WriteGuard` on Concurrent WAL Writes

Comparing `POST /api/articles` (`201`, `c=16` concurrent keep-alive writers) before and after introducing `rain-web`'s compile-time linear FIFO `WriteGuard` (`Cown(WriteTicket)`):

| Implementation | Throughput (`req/s`) | `p50` | `p95` | `p99` |
| --- | ---: | ---: | ---: | ---: |
| `rain-web` (before `WriteGuard`, SQLite `busy_timeout` contention) | 7,043 | `222 µs` | `8.90 ms` | `38.20 ms` |
| `rain-web` (**with linear FIFO `WriteGuard` + full middleware**) | **12,550** | `1.00 ms` | `5.06 ms` | **`6.13 ms`** |
| Laravel Rust (`0.5.0`, `rusqlite` pool) | 9,170 | **`833 µs`** | **`4.04 ms`** | `19.11 ms` |
| Laravel Go (`0.5.0`, `modernc.org/sqlite`) | 6,294 | `1.17 ms` | `5.86 ms` | `33.90 ms` |

FIFO queuing intentionally trades ~`167 µs` median wait over unqueued contention to eliminate SQLite `SQLITE_BUSY` sleep/retry storms, cutting Rain's `p99` by `6.2×` (`3.1×` tighter than Rust, `5.5×` tighter than Go) while boosting total write throughput by `1.78×`.

## Fairness Disclosures

1. **SQLite implementation in Go:** Laravel Go ships `modernc.org/sqlite` (pure-Go transpiled SQLite), whereas Laravel Rust (`rusqlite`) and `rain-web` (`rain-sqlite`) link native C SQLite.
2. **Observability & runtime middleware:** Laravel Go and Laravel Rust execute OpenTelemetry trace-span hooks inside their HTTP kernels even without an external collector configured; `rain-web` does not embed an OTel SDK.
3. **Warm build hygiene:** [`bench_runner.py`](bench_runner.py) injects a unique timestamp nonce into a handler string on every warm-rebuild iteration (`1..3`) so neither Rain's content-addressed cache (`~/.cache/rain`), Go's `GOCACHE`, nor Cargo's incremental cache can return a stale cache hit.

## Reproducing Locally

```bash
python3 -B benchmarks/bench_runner.py
```

Results are written to `/tmp/rain-web-bench-stage/results.json` (override via `RAIN_WEB_BENCH_DIR`). Pass `RAIN_BIN=/path/to/rain` if `rain` is not on `PATH`.
