---
name: validation-and-security
description: Implement declarative request validation with 422 JSON errors, AES-256-GCM encrypted cookie sessions, CSRF protection (419), CORS, security headers, and typed authorization policies in rain-web.
---

# Validation, Sessions & Security Middleware in `rain-web`

## Validation (`rain_web.Validation`)

- Decode JSON bodies with `derive(Json)` (`Json.from_json(InputType, slice)`) or parse HTML forms with `Validation.parse_form_urlencoded(read req.body)`.
- Accumulate field errors on a `Validator` using `required_str`, `min_str`, `max_str`, `min_int`, `max_int`, `alpha_dash`, `in_four`, `email`, `url`, `list_bounds`, and `each_alpha_dash`.
- When `Validation.fails(read v)`, return `Validation.to_422_response(read v)` to emit Laravel-shaped `422` JSON (`{"message":"...","errors":{"field":["..."]}}`).

## Middleware & Sessions (`rain_web.Middleware`, `rain_web.Session`)

- **Security Headers:** Applied automatically to every Web and API response (`X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: strict-origin-when-cross-origin`).
- **CORS:** Configured via `cfg.cors` (`CorsConfig`); handles `OPTIONS` preflight (`204`) and appends `Access-Control-Allow-Origin` + `Vary: Origin`.
- **Encrypted Sessions & CSRF (`RouteGroup.Web`):** `Session.start_web_session` decrypts `laravel_session` with BearSSL constant-time AES-256-GCM (`rain_crypto.Vault`), mints a 20-byte random hex `_token` if absent, and `Middleware.verify_csrf` validates `X-CSRF-TOKEN` / `X-XSRF-TOKEN` via constant-time `slice_ct_eq` on state-changing methods (`419 Page Expired` on mismatch).
- **Authorization Policies:** Write pure policy functions (`fn can_edit(...) -> Bool`) and enforce them with `try Session.authorize(...)` (`403 Forbidden` on failure).
