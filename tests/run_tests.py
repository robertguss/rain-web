import io
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tokenize
import urllib.error
import urllib.request

sys.dont_write_bytecode = True

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SQLITE_REV = "b8b672acbc2ace23d3d87e4edda8317ee1bea0f7"
CRYPTO_REV = "09c3a286458e4f89e291773e9437602316175563"


def find_rain_bin() -> str:
    env_bin = os.environ.get("RAIN_BIN")
    if env_bin and pathlib.Path(env_bin).is_file():
        return str(pathlib.Path(env_bin).resolve())
    found = shutil.which("rain")
    if found:
        return found
    raise AssertionError("rain binary not found on PATH or RAIN_BIN")


def run_cmd(
    cmd: list[str],
    cwd: pathlib.Path | None = None,
    env: dict[str, str] | None = None,
    expect_ok: bool = True,
    timeout: int = 240,
) -> subprocess.CompletedProcess:
    merged = os.environ.copy()
    merged.setdefault("RAIN_CHECK_LEAKS", "1")
    merged.setdefault("UBSAN_OPTIONS", "halt_on_error=1")
    if env:
        merged.update(env)
    res = subprocess.run(
        cmd,
        cwd=str(cwd or REPO_ROOT),
        env=merged,
        text=True,
        capture_output=True,
        timeout=timeout,
    )
    if expect_ok and res.returncode != 0:
        raise AssertionError(
            f"command failed (rc={res.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
        )
    return res


def assert_zero_rain_or_c_like_comments(path: pathlib.Path) -> None:
    text = path.read_text(encoding="utf-8")
    i = 0
    n = len(text)
    line = 1
    in_str = False
    in_chr = False
    in_bt = False
    in_raw_rust = False
    while i < n:
        ch = text[i]
        if ch == "\n":
            line += 1
            if not in_bt and not in_raw_rust:
                in_str = False
                in_chr = False
            i += 1
        elif in_raw_rust:
            if ch == '"' and i + 1 < n and text[i + 1] == "#":
                in_raw_rust = False
                i += 2
            else:
                i += 1
        elif in_bt:
            if ch == "`":
                in_bt = False
            i += 1
        elif in_str:
            if ch == "\\" and i + 1 < n:
                if text[i + 1] == "\n":
                    line += 1
                i += 2
            elif ch == '"':
                in_str = False
                i += 1
            else:
                i += 1
        elif in_chr:
            if ch == "\\" and i + 1 < n:
                i += 2
            elif ch == "'":
                in_chr = False
                i += 1
            else:
                i += 1
        elif ch == "r" and i + 2 < n and text[i + 1] == "#" and text[i + 2] == '"':
            in_raw_rust = True
            i += 3
        elif ch == "`":
            in_bt = True
            i += 1
        elif ch == '"':
            in_str = True
            i += 1
        elif ch == "'":
            in_chr = True
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] in ("/", "*"):
            raise AssertionError(f"forbidden comment in {path}:{line}")
        else:
            i += 1


def assert_zero_python_comments(path: pathlib.Path) -> None:
    raw = path.read_text(encoding="utf-8")
    for tok in tokenize.generate_tokens(io.StringIO(raw).readline):
        if tok.type == tokenize.COMMENT:
            raise AssertionError(f"forbidden comment in {path}:{tok.start[0]}")


def stage_external_example(td: pathlib.Path) -> pathlib.Path:
    app_dir = td / "app"
    shutil.copytree(REPO_ROOT / "examples" / "laravel_bench" / "src", app_dir / "src")
    (app_dir / "rain.toml").write_text(
        "[package]\n"
        'name = "laravel_bench"\n'
        'version = "0.1.0"\n'
        'src_dir = "src"\n\n'
        "[dependencies]\n"
        f'rain_web = {{ path = "{REPO_ROOT.resolve()}" }}\n'
        f'rain_sqlite = {{ git = "https://github.com/robertguss/rain-sqlite.git", rev = "{SQLITE_REV}" }}\n'
        f'rain_crypto = {{ git = "https://github.com/robertguss/rain-crypto.git", rev = "{CRYPTO_REV}" }}\n',
        encoding="utf-8",
    )
    return app_dir


def gate1_hygiene_and_format(rain_bin: str) -> None:
    for p in REPO_ROOT.rglob("*"):
        if not p.is_file():
            continue
        if any(part in p.parts for part in (".git", "target", "upstream", "bin", "__pycache__")):
            continue
        if p.suffix in (".rain", ".go", ".rs"):
            assert_zero_rain_or_c_like_comments(p)
        elif p.suffix == ".py":
            assert_zero_python_comments(p)

    for src in sorted((REPO_ROOT / "src").glob("*.rain")):
        run_cmd([rain_bin, "format", "--check", "--forbid-comments", str(src)])
    for src in sorted((REPO_ROOT / "examples" / "laravel_bench" / "src").rglob("*.rain")):
        run_cmd([rain_bin, "format", "--check", "--forbid-comments", str(src)])

    run_cmd([rain_bin, "check", "src/server.rain"])
    run_cmd([rain_bin, "check", "src/validation.rain"])
    print("GATE 1 PASS: zero comments, rain format --check, core typecheck")


def gate2_lock_and_audit(rain_bin: str, app_dir: pathlib.Path) -> None:
    run_cmd([rain_bin, "lock"], cwd=app_dir)
    res = run_cmd([rain_bin, "audit", "src/main.rain"], cwd=app_dir)
    out = res.stdout + res.stderr
    if "AUDIT OK" not in out:
        raise AssertionError(f"expected AUDIT OK, got:\n{out}")
    if "panic_sites  : 0 function(s)" not in out:
        raise AssertionError(f"expected 0 panic sites, got:\n{out}")
    if "pinned_ok=true" not in out:
        raise AssertionError(f"expected pinned_ok=true, got:\n{out}")
    print("GATE 2 PASS: rain lock + rain audit (AUDIT OK, 0 panic sites, pinned_ok=true)")


def gate3_sanitized_feature_tests(rain_bin: str, app_dir: pathlib.Path) -> None:
    res = run_cmd([rain_bin, "test", "--sanitize", "src/main.rain"], cwd=app_dir)
    if "0 failed" not in res.stdout:
        raise AssertionError(f"feature tests failed:\n{res.stdout}\n{res.stderr}")
    print("GATE 3 PASS: ASan + UBSan + RAIN_CHECK_LEAKS=1 feature tests")


def gate4_capability_confinement(rain_bin: str, td: pathlib.Path) -> None:
    cap_dir = td / "cap_neg"
    (cap_dir / "src").mkdir(parents=True, exist_ok=True)
    (cap_dir / "rain.toml").write_text(
        "[package]\n"
        'name = "cap_neg"\n'
        'version = "0.1.0"\n'
        'src_dir = "src"\n\n'
        "[dependencies]\n"
        f'rain_web = {{ path = "{REPO_ROOT.resolve()}" }}\n'
        f'rain_sqlite = {{ git = "https://github.com/robertguss/rain-sqlite.git", rev = "{SQLITE_REV}" }}\n'
        f'rain_crypto = {{ git = "https://github.com/robertguss/rain-crypto.git", rev = "{CRYPTO_REV}" }}\n',
        encoding="utf-8",
    )
    (cap_dir / "src" / "main.rain").write_text(
        "module CapNeg\n\n"
        "import rain_sqlite.Sqlite\n"
        "import rain_crypto.Vault\n"
        "import rain_web.Web\n\n"
        "fn rogue_handler(\n"
        "    req: read Request,\n"
        "    cfg: read AppConfig,\n"
        "    db: read Db,\n"
        "    write_gate: Cown(WriteTicket),\n"
        "    key: read SecretKey\n"
        ") -> Result(Response, WebError) with Files, Ffi, Entropy, Clock {\n"
        '    let secret = try file_read("/etc/passwd") else WebError.Internal(1)\n'
        "    return Web.json_bytes(read secret)\n"
        "}\n\n"
        "fn main() -> Int {\n"
        "    match Web.new_router() {\n"
        "        ok(rt_init) => {\n"
        "            var rt = rt_init\n"
        '            _ = Web.get(inout rt, "/leak", rogue_handler)\n'
        "        }\n"
        "        err(_) => {\n"
        "        }\n"
        "    }\n"
        "    return 0\n"
        "}\n",
        encoding="utf-8",
    )
    res = run_cmd([rain_bin, "check", "src/main.rain"], cwd=cap_dir, expect_ok=False)
    combined = res.stdout + res.stderr
    if res.returncode == 0 or "R501" not in combined:
        raise AssertionError(f"expected R501 capability rejection, got rc={res.returncode}:\n{combined}")
    print("GATE 4 PASS: R501 compile-time rejection of rogue Files route handler")


def gate5_vopr_soak(rain_bin: str, app_dir: pathlib.Path) -> None:
    res = run_cmd(
        [rain_bin, "sim", "--faults", "oom,clock", "--seeds", "100", "src/vopr.rain"],
        cwd=app_dir,
    )
    if "100/100 seeds passed" not in (res.stdout + res.stderr):
        raise AssertionError(f"VOPR soak failed:\n{res.stdout}\n{res.stderr}")
    print("GATE 5 PASS: 100/100-seed deterministic VOPR OOM/clock fault soak (0 leaks)")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def gate6_live_http_integration(rain_bin: str, app_dir: pathlib.Path, td: pathlib.Path) -> None:
    bin_path = td / "laravel_bench_bin"
    run_cmd([rain_bin, "build", "--release", "src/main.rain", "-o", str(bin_path)], cwd=app_dir)
    port = free_port()
    db_path = td / "live.sqlite"
    proc = subprocess.Popen(
        [str(bin_path), "serve", str(port), str(db_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready = False
        for _ in range(150):
            if proc.poll() is not None:
                out, err = proc.communicate()
                raise AssertionError(f"server exited early: {out}\n{err}")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/up", timeout=0.2) as r:
                    if r.status == 200 and r.read() == b"OK":
                        ready = True
                        break
            except Exception:
                time.sleep(0.02)
        if not ready:
            raise AssertionError("live server did not become ready")

        req_opt = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/articles",
            method="OPTIONS",
            headers={
                "Origin": "https://app.example.com",
                "Access-Control-Request-Method": "POST",
            },
        )
        with urllib.request.urlopen(req_opt, timeout=2.0) as r:
            assert r.status == 204
            assert r.headers.get("Access-Control-Allow-Origin") == "*"
            assert r.headers.get("X-Content-Type-Options") == "nosniff"

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/articles", timeout=2.0) as r:
            assert r.status == 200
            data = json.loads(r.read().decode("utf-8"))
            assert len(data) == 10
            assert data[0]["user"]["name"] == "Taylor Otwell"
            assert len(data[0]["comments"]) == 3

        cookie_val = subprocess.check_output([str(bin_path), "cookie"], text=True).strip()
        req_csrf_bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/web-action",
            method="POST",
            headers={"Cookie": f"laravel_session={cookie_val}"},
            data=b"",
        )
        try:
            urllib.request.urlopen(req_csrf_bad, timeout=2.0)
            raise AssertionError("expected 419 CSRF rejection")
        except urllib.error.HTTPError as e:
            assert e.code == 419

        req_csrf_ok = urllib.request.Request(
            f"http://127.0.0.1:{port}/web-action",
            method="POST",
            headers={
                "Cookie": f"laravel_session={cookie_val}",
                "X-CSRF-TOKEN": "0123456789abcdef0123456789abcdef01234567",
            },
            data=b"",
        )
        with urllib.request.urlopen(req_csrf_ok, timeout=2.0) as r:
            assert r.status == 200
            assert json.loads(r.read().decode("utf-8"))["saved"] is True

        req_dash = urllib.request.Request(
            f"http://127.0.0.1:{port}/dashboard",
            headers={
                "Cookie": f"laravel_session={cookie_val}",
                "X-Inertia": "true",
                "X-Inertia-Version": "1",
            },
        )
        with urllib.request.urlopen(req_dash, timeout=2.0) as r:
            assert r.status == 200
            assert r.headers.get("X-Inertia") == "true"
            payload = json.loads(r.read().decode("utf-8"))
            assert payload["component"] == "Dashboard"
            assert payload["props"]["article_count"] == 100
    finally:
        proc.terminate()
        proc.wait(timeout=3)
    print("GATE 6 PASS: live loopback HTTP/1.1 CORS + CSRF 419/200 + SQLite WAL + Inertia v3")


def main() -> None:
    rain_bin = find_rain_bin()
    gate1_hygiene_and_format(rain_bin)
    with tempfile.TemporaryDirectory(prefix="rain_web_verify_") as raw_td:
        td = pathlib.Path(raw_td)
        app_dir = stage_external_example(td)
        gate2_lock_and_audit(rain_bin, app_dir)
        gate3_sanitized_feature_tests(rain_bin, app_dir)
        gate4_capability_confinement(rain_bin, td)
        gate5_vopr_soak(rain_bin, app_dir)
        gate6_live_http_integration(rain_bin, app_dir, td)
    print("ALL 6 GATES PASSED")


if __name__ == "__main__":
    main()
