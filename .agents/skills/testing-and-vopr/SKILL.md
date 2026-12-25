---
name: testing-and-vopr
description: Write sanitized leak-checked feature tests, compile-time capability confinement checks, and deterministic VOPR fault-injection suites with rain sim for rain-web applications.
---

# Feature Testing & Deterministic VOPR Simulation

## In-Process Feature Tests

Test routes, middleware, validation, sessions, CSRF, and SQLite transactions without binding a socket using `Server.build_test_request` + `Server.dispatch`:

```bash
RAIN_CHECK_LEAKS=1 UBSAN_OPTIONS=halt_on_error=1 rain test --sanitize src/main.rain
```

Always assert zero leaked bytes (`RAIN_CHECK_LEAKS=1`) and zero ASan/UBSan violations.

## Deterministic VOPR Fault Injection (`rain sim`)

Install `MockEntropy` + `MockClock` alongside `AuditedFfi` inside a `vopr.rain` test suite and run:

```bash
RAIN_CHECK_LEAKS=1 rain sim --faults oom,clock --seeds 100 src/vopr.rain
```

Every injected OOM or clock fault must unwind cleanly via `errdefer` / `with ... close` with `0` crashes, `0` leaked `Sqlite.Db`/`Stmt`/`Tx` handles, and `0` unwiped `Vault.SecretKey` handles.

## Supply-Chain & Capability Hygiene

Run `rain lock && rain audit src/main.rain` after dependency updates to confirm `AUDIT OK`, `0` panic sites, and `pinned_ok=true` for every linked FFI symbol.
