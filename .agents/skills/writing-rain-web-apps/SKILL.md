---
name: writing-rain-web-apps
description: Build Laravel-idiomatic full-stack web applications with rain-web, including project structure, segment-trie routing, resource handlers, Inertia v3 responses, and compile-time capability confinement.
---

# Writing `rain-web` Applications

## Project Layout

Match Laravel's domain-first structure under `src/`:
- `src/bootstrap/app.rain` (`module App`) — `AppConfig`, `app_key()`, and `build_router()`.
- `src/routes/api_routes.rain` & `src/routes/web_routes.rain` — Route registration grouped into `RouteGroup.Api` and `RouteGroup.Web`.
- `src/handlers/` — Lean resource-oriented handlers (`index`, `show`, `store`, `update`, `destroy`).
- `src/models/` — Typed structs with `derive(Clone, Json)`, query helpers, eager-loaded relations, and authorization policies.
- `src/database/migrations.rain` — Forward-only transactional SQLite migrations and seeders.
- `src/main.rain` — CLI entrypoint (`serve`, `route:list`) installing OS capability handlers (`AuditedFfi`, `OsEntropy`, `OsClock`, `OsEnv`, `Evented`).

## Handler Contract & Capability Confinement

Every route handler uses the static non-capturing function pointer signature:

```rain
pub fn show(
    req: read Request,
    cfg: read AppConfig,
    db: read Db,
    write_gate: Cown(WriteTicket),
    key: read SecretKey
) -> Result(Response, WebError) with Ffi, Entropy, Clock
```

Handlers statically cannot invoke `Files`, `Process`, `Env`, or outbound `Net` builtins (`R501` compile error). Any handler that performs a SQLite write acquires a compile-time linear FIFO `WriteGuard` via `with wg = Db.lock_write(write_gate) { ... } close Db.unlock_write(take wg)` (`+ CownSync` on the stored router signature, zero FFI inside `when (...)` so `R606` holds).

## Routing & Inertia v3

- Register static routes (`Web.get`, `Web.post`, `Web.put`, `Web.delete`) for zero-allocation O(1) dispatch; dynamic `{param}` routes dispatch through the flat segment trie.
- Constrain parameters with `Web.where_param(inout route, idx, "article", ParamConstraint.Number)` and name routes with `Web.name_route`.
- Render Inertia pages via `Web.inertia_render(read req, read cfg, "Dashboard", read props_json)` — automatically handling `X-Inertia: true`, `Vary: X-Inertia`, `409` + `X-Inertia-Location` on version mismatch, and initial HTML shell responses.
