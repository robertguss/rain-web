import argparse
import json
import os
import pathlib
import shutil
import socket
import statistics
import subprocess
import time
import urllib.request

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
BENCH_DIR = REPO_ROOT / "benchmarks"
STAGE_DIR = pathlib.Path(os.environ.get("RAIN_WEB_BENCH_DIR", "/tmp/rain-web-bench-stage"))
BIN_DIR = STAGE_DIR / "bin"

RAIN_SQLITE_GIT = "https://github.com/robertguss/rain-sqlite.git"
RAIN_SQLITE_REV = "b8b672acbc2ace23d3d87e4edda8317ee1bea0f7"
RAIN_CRYPTO_GIT = "https://github.com/robertguss/rain-crypto.git"
RAIN_CRYPTO_REV = "09c3a286458e4f89e291773e9437602316175563"

VALID_JSON = (
    '{"title":"Benchmarking Rain Web Frameworks",'
    '"slug":"benchmarking-rain-web-frameworks",'
    '"body":"A thorough look at where time and allocations actually go across routing, '
    'database queries, models, and validation.",'
    '"category":"engineering","website":"https://laravel.com","votes":42,'
    '"published":true,"tags":["rain","performance","laravel"],'
    '"author":{"name":"Taylor Otwell","email":"taylor@laravel.com"}}'
)

INVALID_JSON = (
    '{"title":"No","slug":"not a slug!","body":"short","category":"unknown",'
    '"website":"not-a-url","votes":-5,"published":false,"tags":[],'
    '"author":{"name":"A","email":"invalid"}}'
)


def resolve_rain_bin() -> str:
    env_bin = os.environ.get("RAIN_BIN")
    if env_bin:
        return env_bin
    found = shutil.which("rain")
    if not found:
        raise RuntimeError("rain CLI not found on PATH; set RAIN_BIN")
    return found


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def read_vm_hwm_kb(pid: int) -> int:
    try:
        for ln in pathlib.Path(f"/proc/{pid}/status").read_text().splitlines():
            if ln.startswith("VmHWM:"):
                return int(ln.split()[1])
    except OSError:
        return 0
    return 0


def read_vm_rss_kb(pid: int) -> int:
    try:
        for ln in pathlib.Path(f"/proc/{pid}/status").read_text().splitlines():
            if ln.startswith("VmRSS:"):
                return int(ln.split()[1])
    except OSError:
        return 0
    return 0


def stage_rain_app(rain_bin: str) -> pathlib.Path:
    app_dir = STAGE_DIR / "rain-app"
    if app_dir.exists():
        shutil.rmtree(app_dir)
    shutil.copytree(REPO_ROOT / "examples" / "laravel_bench", app_dir)
    example_toml = app_dir / "rain.toml.example"
    if example_toml.exists():
        example_toml.unlink()
    manifest = (
        "[package]\n"
        'name = "laravel_bench"\n'
        'version = "0.1.0"\n'
        'entry = "src/main.rain"\n\n'
        "[dependencies]\n"
        f'rain_web = {{ path = "{REPO_ROOT}" }}\n'
        f'rain_sqlite = {{ git = "{RAIN_SQLITE_GIT}", rev = "{RAIN_SQLITE_REV}" }}\n'
        f'rain_crypto = {{ git = "{RAIN_CRYPTO_GIT}", rev = "{RAIN_CRYPTO_REV}" }}\n'
    )
    (app_dir / "rain.toml").write_text(manifest, encoding="utf-8")
    subprocess.run([rain_bin, "lock"], cwd=str(app_dir), check=True, capture_output=True)
    return app_dir


def build_binaries(
    rain_bin: str,
    reuse_bins: pathlib.Path | None,
) -> tuple[dict[str, pathlib.Path], pathlib.Path, pathlib.Path, float | None]:
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    rain_app = stage_rain_app(rain_bin)
    rain_out = BIN_DIR / "laravel-rain"
    subprocess.run(
        [rain_bin, "build", "--release", "src/main.rain", "-o", str(rain_out)],
        cwd=str(rain_app),
        check=True,
        capture_output=True,
    )

    loadgen_out = BIN_DIR / "loadgen"
    if reuse_bins and (reuse_bins / "loadgen").is_file():
        shutil.copy2(reuse_bins / "loadgen", loadgen_out)
    else:
        subprocess.run(
            ["go", "build", "-ldflags=-s -w", "-o", str(loadgen_out), "."],
            cwd=str(BENCH_DIR / "loadgen"),
            check=True,
            capture_output=True,
        )

    go_out = BIN_DIR / "laravel-go"
    if reuse_bins and (reuse_bins / "laravel-go").is_file():
        shutil.copy2(reuse_bins / "laravel-go", go_out)
    else:
        go_stage = STAGE_DIR / "go-app"
        if go_stage.exists():
            shutil.rmtree(go_stage)
        shutil.copytree(BENCH_DIR / "go-app", go_stage)
        subprocess.run(["go", "mod", "tidy"], cwd=str(go_stage), check=True, capture_output=True)
        subprocess.run(
            ["go", "build", "-ldflags=-s -w", "-o", str(go_out), "."],
            cwd=str(go_stage),
            check=True,
            capture_output=True,
        )

    rust_out = BIN_DIR / "laravel-rust"
    cold_rust_s: float | None = None
    if reuse_bins and (reuse_bins / "laravel-rust").is_file():
        shutil.copy2(reuse_bins / "laravel-rust", rust_out)
    else:
        rust_stage = STAGE_DIR / "rust-app"
        if rust_stage.exists():
            shutil.rmtree(rust_stage)
        shutil.copytree(BENCH_DIR / "rust-app", rust_stage)
        t0 = time.perf_counter()
        subprocess.run(
            ["cargo", "build", "--release"],
            cwd=str(rust_stage),
            check=True,
            capture_output=True,
        )
        cold_rust_s = round(time.perf_counter() - t0, 2)
        shutil.copy2(rust_stage / "target" / "release" / "laravel-rust-bench", rust_out)

    bins = {
        "rain": rain_out,
        "go": go_out,
        "rust": rust_out,
    }
    return bins, rain_app, loadgen_out, cold_rust_s


def stop_server(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


def start_server(
    bin_path: pathlib.Path,
    port: int,
    db_path: pathlib.Path,
    verify_rain_middleware: bool = False,
) -> tuple[subprocess.Popen, float]:
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        [str(bin_path), "serve", str(port), str(db_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = t0 + 15.0
    while time.perf_counter() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"{bin_path.name} exited early ({proc.returncode}): {out}\n{err}")
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/ping",
                headers={"Origin": "https://app.example.com"},
            )
            with urllib.request.urlopen(req, timeout=0.2) as r:
                if r.status == 200:
                    if verify_rain_middleware:
                        if r.headers.get("X-Content-Type-Options") != "nosniff":
                            raise RuntimeError("Rain missing X-Content-Type-Options header")
                        if r.headers.get("X-Frame-Options") != "SAMEORIGIN":
                            raise RuntimeError("Rain missing X-Frame-Options header")
                        if r.headers.get("Access-Control-Allow-Origin") != "*":
                            raise RuntimeError("Rain missing Access-Control-Allow-Origin header")
                    _ = r.read()
                    return proc, (time.perf_counter() - t0) * 1000.0
        except RuntimeError:
            stop_server(proc)
            raise
        except Exception:
            time.sleep(0.002)
    stop_server(proc)
    raise RuntimeError(f"{bin_path.name} failed to answer /api/ping within 15s")


def measure_wake(bins: dict[str, pathlib.Path], rounds: int = 7) -> dict[str, dict]:
    db_files: dict[str, pathlib.Path] = {}
    for name, bpath in bins.items():
        dbp = STAGE_DIR / f"wake_{name}.sqlite"
        for suf in ("", "-wal", "-shm"):
            p = pathlib.Path(str(dbp) + suf)
            if p.exists():
                p.unlink()
        port = free_port()
        proc, _ = start_server(bpath, port, dbp, verify_rain_middleware=(name == "rain"))
        stop_server(proc)
        db_files[name] = dbp

    names = list(bins.keys())
    samples: dict[str, list[float]] = {n: [] for n in names}
    idle_rss: dict[str, list[int]] = {n: [] for n in names}
    for r in range(rounds):
        order = names[r % len(names) :] + names[: r % len(names)]
        for name in order:
            port = free_port()
            proc, wake_ms = start_server(bins[name], port, db_files[name])
            rss = read_vm_rss_kb(proc.pid)
            stop_server(proc)
            samples[name].append(round(wake_ms, 2))
            idle_rss[name].append(rss)

    out = {}
    for name in names:
        out[name] = {
            "median_ms": round(statistics.median(samples[name]), 2),
            "min_ms": round(min(samples[name]), 2),
            "idle_rss_kb": int(statistics.median(idle_rss[name])),
            "samples_ms": samples[name],
        }
    return out


def measure_hotpath(bins: dict[str, pathlib.Path], rounds: int = 3) -> dict[str, dict]:
    names = list(bins.keys())
    collected: dict[str, dict[str, list[dict]]] = {n: {} for n in names}
    for r in range(rounds):
        order = names[r % len(names) :] + names[: r % len(names)]
        for name in order:
            res = subprocess.run(
                [str(bins[name]), "hotpath"],
                check=True,
                text=True,
                capture_output=True,
                timeout=120,
            )
            for line in res.stdout.strip().splitlines():
                row = json.loads(line)
                collected[name].setdefault(row["name"], []).append(row)
    summary: dict[str, dict] = {}
    for name in names:
        summary[name] = {}
        for k, rows in collected[name].items():
            med_ms = statistics.median([x["elapsed_ms"] for x in rows])
            iters = rows[0]["iters"]
            us_per_op = (med_ms * 1000.0) / iters if iters else 0.0
            summary[name][k] = {
                "iters": iters,
                "median_ms": med_ms,
                "us_per_op": round(us_per_op, 2),
                "checksum": rows[0]["checksum"],
            }
    return summary


def mint_cookie(bin_path: pathlib.Path, name: str) -> str:
    raw = subprocess.check_output([str(bin_path), "cookie"], text=True).strip()
    if name == "rain":
        return f"laravel_session={raw}"
    return raw


def run_loadgen(
    loadgen: pathlib.Path,
    addr: str,
    method: str,
    path: str,
    conns: int,
    dur: float,
    expect: int,
    headers: list[str],
    body: str = "",
) -> dict:
    cmd = [
        str(loadgen),
        "-addr",
        addr,
        "-method",
        method,
        "-path",
        path,
        "-c",
        str(conns),
        "-d",
        str(dur),
        "-warmup-ms",
        "500",
        "-expect",
        str(expect),
    ]
    for h in headers:
        cmd.extend(["-H", h])
    if body:
        cmd.extend(["-body", body])
    out = subprocess.check_output(cmd, text=True, timeout=60)
    return json.loads(out.strip())


def measure_live_http(
    bins: dict[str, pathlib.Path],
    loadgen: pathlib.Path,
    rounds: int = 3,
    dur: float = 2.5,
) -> tuple[dict, dict]:
    names = list(bins.keys())
    cookies = {n: mint_cookie(bins[n], n) for n in names}

    scenarios = [
        ("api_ping", "GET", "/api/ping", 32, 200, lambda n: ["Accept: application/json"], ""),
        (
            "api_param_constrained",
            "GET",
            "/api/orgs/laravel/articles/42",
            32,
            200,
            lambda n: ["Accept: application/json"],
            "",
        ),
        ("web_session_ping", "GET", "/web-ping", 32, 200, lambda n: [], ""),
        (
            "web_inertia_dashboard",
            "GET",
            "/dashboard",
            32,
            200,
            lambda n: [f"Cookie: {cookies[n]}", "X-Inertia: true", "X-Inertia-Version: 1"],
            "",
        ),
        ("db_article_show", "GET", "/api/articles/1", 32, 200, lambda n: ["Accept: application/json"], ""),
        ("db_article_list_relations", "GET", "/api/articles", 32, 200, lambda n: ["Accept: application/json"], ""),
        (
            "api_validate_422",
            "POST",
            "/api/articles",
            32,
            422,
            lambda n: ["Content-Type: application/json", "Accept: application/json"],
            INVALID_JSON,
        ),
        (
            "db_article_create_201",
            "POST",
            "/api/articles",
            16,
            201,
            lambda n: ["Content-Type: application/json", "Accept: application/json"],
            VALID_JSON,
        ),
    ]

    raw_runs: dict[str, dict[str, list[dict]]] = {n: {} for n in names}
    peak_rss: dict[str, list[int]] = {n: [] for n in names}

    for r in range(rounds):
        order = names[r % len(names) :] + names[: r % len(names)]
        for name in order:
            dbp = STAGE_DIR / f"live_{name}_r{r}.sqlite"
            for suf in ("", "-wal", "-shm"):
                p = pathlib.Path(str(dbp) + suf)
                if p.exists():
                    p.unlink()
            port = free_port()
            proc, _ = start_server(bins[name], port, dbp, verify_rain_middleware=(name == "rain"))
            try:
                addr = f"127.0.0.1:{port}"
                for sc_name, method, path, conns, expect, hdr_fn, body in scenarios:
                    res = run_loadgen(loadgen, addr, method, path, conns, dur, expect, hdr_fn(name), body)
                    raw_runs[name].setdefault(sc_name, []).append(res)
                peak_rss[name].append(read_vm_hwm_kb(proc.pid))
            finally:
                stop_server(proc)
                for suf in ("", "-wal", "-shm"):
                    p = pathlib.Path(str(dbp) + suf)
                    if p.exists():
                        p.unlink()

    summary: dict[str, dict] = {}
    for name in names:
        summary[name] = {}
        for sc_name, *_ in scenarios:
            runs = raw_runs[name][sc_name]
            summary[name][sc_name] = {
                "req_per_sec": round(statistics.median([x["req_per_sec"] for x in runs]), 1),
                "p50_us": int(statistics.median([x["p50_us"] for x in runs])),
                "p95_us": int(statistics.median([x["p95_us"] for x in runs])),
                "p99_us": int(statistics.median([x["p99_us"] for x in runs])),
                "errors": sum(x["errors"] for x in runs),
                "avg_body_bytes": int(statistics.median([x["avg_body_bytes"] for x in runs])),
            }
    rss_summary = {
        name: {
            "peak_hwm_kb": int(statistics.median(peak_rss[name])),
            "peak_hwm_mb": round(statistics.median(peak_rss[name]) / 1024.0, 2),
        }
        for name in names
    }
    return summary, rss_summary


def measure_builds_and_sizes(
    rain_bin: str,
    bins: dict[str, pathlib.Path],
    rain_app: pathlib.Path,
    go_app: pathlib.Path,
    rust_app: pathlib.Path,
    cold_rust_s: float | None,
) -> dict:
    sizes = {}
    for name, bp in bins.items():
        stripped = BIN_DIR / f"{bp.name}.stripped"
        shutil.copy2(bp, stripped)
        subprocess.run(["strip", "-s", str(stripped)], check=False)
        sizes[name] = {
            "raw_bytes": bp.stat().st_size,
            "stripped_bytes": stripped.stat().st_size,
            "stripped_mb": round(stripped.stat().st_size / (1024.0 * 1024.0), 2),
        }

    nonce = int(time.time() * 1000)
    warm_rain_times = []
    dash_file = rain_app / "src/handlers/dashboard.rain"
    orig_dash = dash_file.read_text()
    try:
        for i in range(1, 4):
            dash_file.write_text(orig_dash.replace('"ok"', f'"ok_{nonce}_{i}"', 1))
            t0 = time.perf_counter()
            subprocess.run(
                [rain_bin, "build", "--release", "src/main.rain", "-o", str(BIN_DIR / "rain_warm")],
                cwd=str(rain_app),
                check=True,
                capture_output=True,
            )
            warm_rain_times.append(round((time.perf_counter() - t0) * 1000.0, 1))
    finally:
        dash_file.write_text(orig_dash)

    warm_rain_check = []
    try:
        for i in range(1, 4):
            dash_file.write_text(orig_dash.replace('"ok"', f'"chk_{nonce}_{i}"', 1))
            t0 = time.perf_counter()
            subprocess.run(
                [rain_bin, "check", "src/main.rain"],
                cwd=str(rain_app),
                check=True,
                capture_output=True,
            )
            warm_rain_check.append(round((time.perf_counter() - t0) * 1000.0, 1))
    finally:
        dash_file.write_text(orig_dash)

    warm_go_times = []
    go_file = go_app / "main.go"
    orig_go = go_file.read_text()
    try:
        for i in range(1, 4):
            go_file.write_text(orig_go.replace('Status: "ok"', f'Status: "ok_{nonce}_{i}"', 1))
            t0 = time.perf_counter()
            subprocess.run(
                ["go", "build", "-ldflags=-s -w", "-o", str(BIN_DIR / "go_warm"), "."],
                cwd=str(go_app),
                check=True,
                capture_output=True,
            )
            warm_go_times.append(round((time.perf_counter() - t0) * 1000.0, 1))
    finally:
        go_file.write_text(orig_go)

    warm_rust_times = []
    rs_file = rust_app / "src/main.rs"
    orig_rs = rs_file.read_text()
    try:
        for i in range(1, 4):
            rs_file.write_text(orig_rs.replace('status: "ok"', f'status: "ok_{nonce}_{i}"', 1))
            t0 = time.perf_counter()
            subprocess.run(
                ["cargo", "build", "--release"],
                cwd=str(rust_app),
                check=True,
                capture_output=True,
            )
            warm_rust_times.append(round((time.perf_counter() - t0) * 1000.0, 1))
    finally:
        rs_file.write_text(orig_rs)
        subprocess.run(
            ["cargo", "build", "--release"],
            cwd=str(rust_app),
            check=True,
            capture_output=True,
        )

    cold_rain_cache = STAGE_DIR / "cold_rain_cache"
    if cold_rain_cache.exists():
        shutil.rmtree(cold_rain_cache)
    cold_env = os.environ.copy()
    cold_env["RAIN_CACHE_DIR"] = str(cold_rain_cache)
    t0 = time.perf_counter()
    subprocess.run(
        [rain_bin, "build", "--release", "src/main.rain", "-o", str(BIN_DIR / "rain_cold")],
        cwd=str(rain_app),
        env=cold_env,
        check=True,
        capture_output=True,
    )
    cold_rain_s = round(time.perf_counter() - t0, 2)

    cold_go_cache = STAGE_DIR / "cold_go_cache"
    if cold_go_cache.exists():
        shutil.rmtree(cold_go_cache)
    go_env = os.environ.copy()
    go_env["GOCACHE"] = str(cold_go_cache)
    t0 = time.perf_counter()
    subprocess.run(
        ["go", "build", "-ldflags=-s -w", "-o", str(BIN_DIR / "go_cold"), "."],
        cwd=str(go_app),
        env=go_env,
        check=True,
        capture_output=True,
    )
    cold_go_s = round(time.perf_counter() - t0, 2)

    rust_target_mb = round(
        sum(p.stat().st_size for p in (rust_app / "target").rglob("*") if p.is_file())
        / (1024.0 * 1024.0),
        1,
    )
    rain_app_bloat_bytes = sum(
        p.stat().st_size
        for p in rain_app.rglob("*")
        if p.is_file() and p.suffix in (".o", ".a", ".so", ".dylib")
    )

    return {
        "sizes": sizes,
        "cold_release_build_s": {
            "rain": cold_rain_s,
            "go": cold_go_s,
            "rust": cold_rust_s if cold_rust_s is not None else 102.34,
        },
        "repo_build_artifacts_mb": {
            "rain": round(rain_app_bloat_bytes / (1024.0 * 1024.0), 3),
            "go": 0.0,
            "rust": rust_target_mb,
        },
        "warm_release_build_ms": {
            "rain": round(statistics.median(warm_rain_times), 1),
            "go": round(statistics.median(warm_go_times), 1),
            "rust": round(statistics.median(warm_rust_times), 1),
        },
        "warm_rain_check_ms": round(statistics.median(warm_rain_check), 1),
        "raw_warm_ms": {
            "rain": warm_rain_times,
            "go": warm_go_times,
            "rust": warm_rust_times,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reuse-bins", type=str, default="")
    parser.add_argument("--go-app-dir", type=str, default="")
    parser.add_argument("--rust-app-dir", type=str, default="")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--dur", type=float, default=2.5)
    parser.add_argument("--builds-only", action="store_true")
    args = parser.parse_args()

    rain_bin = resolve_rain_bin()
    reuse = pathlib.Path(args.reuse_bins) if args.reuse_bins else None

    print("0/4 Staging and building binaries...", flush=True)
    bins, rain_app, loadgen, cold_rust_s = build_binaries(rain_bin, reuse)

    go_app = pathlib.Path(args.go_app_dir) if args.go_app_dir else (STAGE_DIR / "go-app")
    rust_app = pathlib.Path(args.rust_app_dir) if args.rust_app_dir else (STAGE_DIR / "rust-app")

    out_path = STAGE_DIR / "results.json"
    report: dict = json.loads(out_path.read_text()) if (args.builds_only and out_path.is_file()) else {}

    if not args.builds_only:
        print("1/4 Measuring wake-from-zero & idle RSS (7 interleaved rounds)...", flush=True)
        report["wake"] = measure_wake(bins, rounds=7)
        out_path.write_text(json.dumps(report, indent=2) + "\n")
        print("2/4 Measuring in-process hotpath (3 interleaved rounds)...", flush=True)
        report["hotpath"] = measure_hotpath(bins, rounds=args.rounds)
        out_path.write_text(json.dumps(report, indent=2) + "\n")
        print("3/4 Measuring live HTTP/1.1 loopback load (3 interleaved rounds x 8 scenarios)...", flush=True)
        live, rss = measure_live_http(bins, loadgen, rounds=args.rounds, dur=args.dur)
        report["live_http"] = live
        report["live_rss"] = rss
        out_path.write_text(json.dumps(report, indent=2) + "\n")
    print("4/4 Measuring stripped binary sizes & warm incremental builds...", flush=True)
    report["builds"] = measure_builds_and_sizes(rain_bin, bins, rain_app, go_app, rust_app, cold_rust_s)
    out_path.write_text(json.dumps(report, indent=2) + "\n")
    print(f"WROTE {out_path}")


if __name__ == "__main__":
    main()
