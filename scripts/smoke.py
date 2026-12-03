#!/usr/bin/env python3
"""Smoke check against a real server.

Starts `python -m app` on a random free loopback port against a temp git repo built from the
synthetic test fixture (tests/fixtures), curls every top-level page and one detail page per
drone / repair / part / battery, asserts 200, checks that a cross-site POST is refused, then
restarts it with FLEET_TOKEN set and checks the login flow, then stops everything.
Never touches a real vault or hardware (FLEET_TOOL -> stub).

Usage:  python scripts/smoke.py        (with the project's virtualenv active)
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests.conftest import make_vault  # noqa: E402

PY = Path(sys.executable)
CURL = shutil.which("curl") or "curl"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def curl(url: str, *extra: str) -> tuple[int, str]:
    r = subprocess.run([CURL, "-s", "-o", "/dev/null", "-w", "%{http_code} %{redirect_url}", *extra, url], capture_output=True, text=True)
    code, _, redirect = r.stdout.partition(" ")
    return int(code or 0), redirect


def start(env: dict, port: int) -> subprocess.Popen:
    p = subprocess.Popen([str(PY), "-m", "app"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=ROOT)
    for _ in range(100):
        time.sleep(0.1)
        if curl(f"http://127.0.0.1:{port}/healthz")[0] == 200:
            return p
        if p.poll() is not None:
            break
    out = p.stdout.read() if p.stdout else ""
    raise SystemExit(f"server failed to start:\n{out}")


def stop(p: subprocess.Popen) -> None:
    p.terminate()
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="fleet-smoke-"))
    vault = make_vault(tmp)
    port = free_port()
    env = {**os.environ, "FLEET_VAULT": str(vault), "FLEET_TOOL": str(ROOT / "tests/stubs/fleet_ok.sh"),
           "FLEET_DB": str(tmp / "cache/index.sqlite"), "FLEET_PORT": str(port), "FLEET_HOST": "127.0.0.1"}
    for k in ("FLEET_TOKEN", "FLEET_ALLOW_NO_TOKEN", "FLEET_UI_DIR", "FLEET_BASE_URL", "FLEET_ALLOWED_HOSTS",
              "FLEET_SSL_CERT", "FLEET_SSL_KEY"):
        env.pop(k, None)
    base = f"http://127.0.0.1:{port}"
    failures: list[str] = []
    results: list[tuple[str, int]] = []

    pages = ["/", "/repairs", "/parts", "/batteries", "/flights", "/sites", "/shopping", "/spend", "/qr", "/snapshot",
             "/setup", "/search?q=multimeter", "/api/fleet",
             "/drone/demo-5in", "/drone/demo-3in", "/drone/demo-10in", "/drone/demo-whoop",
             "/drones", "/drone/demo-5in?tab=config", "/drone/demo-5in?tab=docs", "/drone/demo-5in?tab=tunes",
             "/drone/demo-5in/remap",
             "/repairs/R-0001", "/parts/d5-frame", "/batteries/6S-1300-A", "/note/Demo%20radio"]
    proc = start(env, port)
    try:
        for path in pages:
            code, _ = curl(base + path)
            results.append((path, code))
            if code != 200:
                failures.append(f"{path} -> {code}")
        # one write through the API and the dirty guard
        r = subprocess.run([CURL, "-s", "-X", "POST", "-H", "content-type: application/json", "-d", '{"text":"smoke log"}',
                            f"{base}/api/repairs/R-0001/log"], capture_output=True, text=True)
        if '"ok":true' not in r.stdout.replace(" ", ""):
            failures.append(f"api write failed: {r.stdout}")
        note = vault / "Demo 10in long range.md"
        note.write_text(note.read_text() + "\nedited elsewhere\n")
        code, _ = curl(f"{base}/api/drones/demo-10in/issues", "-X", "POST", "-H", "content-type: application/json", "-d", '{"text":"x"}')
        results.append(("POST /api/drones/demo-10in/issues (dirty)", code))
        if code != 409:
            failures.append(f"dirty guard expected 409, got {code}")
        # cross-site write: refused; same-origin write: accepted
        code, _ = curl(f"{base}/api/repairs/R-0001/log", "-X", "POST", "-H", "content-type: application/json",
                       "-H", "Origin: https://evil.example", "-d", '{"text":"cross-site"}')
        results.append(("POST /api/repairs/R-0001/log (foreign Origin)", code))
        if code != 403:
            failures.append(f"cross-site POST expected 403, got {code}")
        code, _ = curl(f"{base}/api/repairs/R-0001/log", "-X", "POST", "-H", "content-type: application/json",
                       "-H", f"Origin: {base}", "-d", '{"text":"same origin"}')
        results.append(("POST /api/repairs/R-0001/log (same Origin)", code))
        if code != 200:
            failures.append(f"same-origin POST expected 200, got {code}")
        code, _ = curl(f"{base}/photos/../fleet.json", "--path-as-is")
        results.append(("GET /photos/../fleet.json (--path-as-is)", code))
        if code != 404:
            failures.append(f"traversal expected 404, got {code}")
    finally:
        stop(proc)

    # token mode
    env_tok = {**env, "FLEET_TOKEN": "smoke-token"}
    proc = start(env_tok, port)
    try:
        for path in ["/", "/drone/demo-5in", "/repairs", "/parts", "/batteries"]:
            code, redirect = curl(base + path)
            results.append((f"{path} (token, no cookie)", code))
            if code != 303 or "/login?next=" not in redirect:
                failures.append(f"token: {path} -> {code} {redirect}")
        code, _ = curl(f"{base}/api/fleet")
        results.append(("/api/fleet (token, no header)", code))
        if code != 401:
            failures.append(f"token api: expected 401, got {code}")
        jar = str(tmp / "cookies.txt")
        code, _ = curl(f"{base}/login", "-c", jar, "-d", "token=smoke-token&next=/")
        results.append(("POST /login (right token)", code))
        if code != 303:
            failures.append(f"login: expected 303, got {code}")
        code, _ = curl(f"{base}/", "-b", jar)
        results.append(("/ (login cookie)", code))
        if code != 200:
            failures.append(f"login cookie: expected 200, got {code}")
        code, _ = curl(f"{base}/", "-H", "Cookie: fleet_token=smoke-token")
        results.append(("/ (raw token as cookie)", code))
        if code != 303:
            failures.append(f"raw token cookie must not be a session: expected 303, got {code}")
        code, _ = curl(f"{base}/api/fleet", "-H", "Authorization: Bearer smoke-token")
        results.append(("/api/fleet (bearer)", code))
        if code != 200:
            failures.append(f"bearer: expected 200, got {code}")
    finally:
        stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)

    for path, code in results:
        print(f"{code:>4}  {path}")
    if failures:
        print("\nFAILURES:\n  " + "\n  ".join(failures))
        return 1
    print(f"\nsmoke OK: {len(results)} requests on port {port}, server stopped, temp vault removed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
