"""Security regression tests: secure defaults, cross-site writes, uploads, file serving, path traversal
(against a real uvicorn on loopback), auth details, redirects, and vault write safety."""
from __future__ import annotations

import http.client
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import bfparse
from app import vault as V
from app.config import ConfigError, Settings, is_loopback
from app.main import create_app
from app.vault import BadInput, NotFound, Vault
from tests.conftest import FIXTURE, ROOT, STUBS, git, make_settings, make_vault

EVIL = "https://evil.example"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 32


def mk(vault_dir: Path, tmp: Path, base_url: str = "http://testserver", follow: bool = False, client=("testclient", 50000),
       **kw) -> TestClient:
    return TestClient(create_app(make_settings(vault_dir, tmp, **kw)), base_url=base_url, follow_redirects=follow, client=client)


def commits(vault_dir: Path) -> int:
    return int(git(vault_dir, "rev-list", "--count", "HEAD").stdout.strip())


def clean(vault_dir: Path) -> bool:
    return not git(vault_dir, "status", "--porcelain").stdout.strip()


# ---- configuration and startup -------------------------------------------------------------------

def test_defaults_are_local_and_tokenless_network_is_refused():
    s = Settings()
    assert s.host == "127.0.0.1" and s.vault is None and s.tool is None and not s.allow_no_token
    with pytest.raises(ConfigError, match="FLEET_VAULT is not set"):
        s.check_vault()
    s.check_bind()                                           # loopback needs neither token nor opt-out
    for host in ("0.0.0.0", "::", "192.168.1.20", "fleet.lan"):
        with pytest.raises(ConfigError, match="refusing to listen"):
            Settings(host=host).check_bind()
        Settings(host=host, token="t").check_bind()
        Settings(host=host, allow_no_token=True).check_bind()
    for host in ("127.0.0.1", "localhost", "::1", "[::1]", "127.8.9.1"):
        assert is_loopback(host)
    assert not is_loopback("0.0.0.0") and not is_loopback("example.com")
    from app.web import network_address
    assert is_loopback("::ffff:127.0.0.1") and not network_address("::ffff:127.0.0.1") and not network_address("127.0.0.1")
    assert network_address("::ffff:192.168.1.5") and network_address("192.168.1.5") and network_address("fe80::1")
    assert not network_address("testserver") and not network_address("/run/fleet.sock") and not network_address("")
    e = Settings.from_env({"FLEET_VAULT": "/v", "FLEET_HOST": "0.0.0.0", "FLEET_ALLOW_NO_TOKEN": "1",
                           "FLEET_ALLOWED_HOSTS": "fleet.lan, 10.0.0.5", "FLEET_BASE_URL": "https://fleet.lan"})
    assert e.allow_no_token and e.allowed_hosts == ["fleet.lan", "10.0.0.5"] and e.tool is None
    e.check_bind()
    assert not Settings.from_env({"FLEET_ALLOW_NO_TOKEN": "0"}).allow_no_token
    with pytest.raises(ConfigError, match="FLEET_PORT"):
        Settings.from_env({"FLEET_PORT": "http"})


def run_app(env: dict, *args: str) -> subprocess.CompletedProcess:
    base = {k: v for k, v in os.environ.items() if not k.startswith("FLEET_")}
    return subprocess.run([sys.executable, *(args or ("-m", "app"))], cwd=ROOT, env={**base, **env},
                          capture_output=True, text=True, timeout=60)


def test_startup_errors_are_one_line_without_traceback(tmp_path):
    r = run_app({})
    assert r.returncode == 2 and "FLEET_VAULT is not set" in r.stderr and "Traceback" not in r.stderr + r.stdout
    assert len(r.stderr.strip().splitlines()) == 1
    r = run_app({"FLEET_VAULT": str(tmp_path / "missing")})
    assert r.returncode == 2 and "does not exist" in r.stderr and "Traceback" not in r.stderr
    r = run_app({"FLEET_VAULT": str(FIXTURE), "FLEET_HOST": "0.0.0.0"})
    assert r.returncode == 2 and "refusing to listen on 0.0.0.0 without a token" in r.stderr and "Traceback" not in r.stderr
    assert "FLEET_TOKEN" in r.stderr and "FLEET_ALLOW_NO_TOKEN=1" in r.stderr
    # an ASGI server importing app.main:app gets the same one-liner
    r = run_app({}, "-m", "uvicorn", "app.main:app", "--port", str(free_port()))
    assert r.returncode != 0 and "FLEET_VAULT is not set" in r.stderr and "Traceback" not in r.stderr + r.stdout


def test_importing_the_app_needs_no_vault():
    r = run_app({}, "-c", "import app.main, app.config; print('imported')")
    assert r.returncode == 0 and r.stdout.strip() == "imported"


def test_requests_arriving_on_a_network_address_need_token_or_opt_out(vault_dir, tmp_path):
    lan = "http://192.168.50.7:8787"
    with mk(vault_dir, tmp_path, base_url=lan) as c:                       # no token, no opt-out
        r = c.get("/")
        assert r.status_code == 403 and "FLEET_ALLOW_NO_TOKEN" in r.text
        assert c.get("/api/fleet").status_code == 403 and c.post("/api/sites", json={"name": "x"}).status_code == 403
    assert not (vault_dir / "sites.yaml").read_text().count("name: x")
    with mk(vault_dir, tmp_path, base_url=lan, allow_no_token=True) as c:  # the documented password-less LAN mode
        assert c.get("/").status_code == 200 and c.get("/api/fleet").status_code == 200
    with mk(vault_dir, tmp_path, base_url=lan, token="t0ken") as c:
        assert c.get("/").status_code == 303 and c.get("/api/fleet", headers={"Authorization": "Bearer t0ken"}).status_code == 200
    with mk(vault_dir, tmp_path, base_url="http://127.0.0.1:8787") as c:   # loopback is always served
        assert c.get("/").status_code == 200


def test_passwordless_lan_deployment_with_spa_keeps_working(vault_dir, tmp_path, monkeypatch):
    """The shape of an existing deployment: explicit vault, FLEET_TOOL=/bin/false, HTTPS, a separately built
    SPA at /, classic UI at /classic/, no token; plus the two new lines FLEET_HOST=0.0.0.0 and
    FLEET_ALLOW_NO_TOKEN=1. Every client it has today keeps working."""
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("spa shell")
    (ui / "assets" / "index-Ab12cd34.js").write_text("console.log(1)")
    (ui / "sw.js").write_text("worker")
    monkeypatch.setenv("FLEET_UI_DIR", str(ui))
    env = {"FLEET_VAULT": str(vault_dir), "FLEET_TOOL": "/bin/false", "FLEET_PORT": "8787", "FLEET_DB": str(tmp_path / "i.sqlite"),
           "FLEET_HOST": "0.0.0.0", "FLEET_ALLOW_NO_TOKEN": "1"}
    s = Settings.from_env(env)
    s.check_vault()
    s.check_bind()
    lan = "https://10.20.30.40:8787"
    same = {"Origin": lan, "Sec-Fetch-Site": "same-origin"}
    with TestClient(create_app(s), base_url=lan, follow_redirects=False, client=("10.20.30.99", 51000)) as c:
        assert c.get("/").text == "spa shell" and c.get("/sw.js").text == "worker"
        assert c.get("/assets/index-Ab12cd34.js").headers["content-type"].startswith(("text/javascript", "application/javascript"))
        assert c.get("/login").status_code == 303 and c.get("/login").headers["location"] == "/"      # no token: no login page
        assert "Fleet" in c.get("/classic/").text and c.get("/classic/parts").status_code == 200
        for path in ("/api/fleet", "/api/dashboard", "/api/drones/demo-5in/workspace", "/api/parts", "/api/setup"):
            assert c.get(path).status_code == 200, path
        assert c.get("/api/setup").json()["tool_available"] is True                                  # /bin/false counts as configured
        # the SPA: same-origin JSON and multipart
        assert c.post("/api/drones/demo-5in/issues", json={"text": "from the spa"}, headers=same).status_code == 200
        r = c.post("/api/drones/demo-5in/photos", files={"photo": ("p.jpg", JPEG)}, data={"caption": "c"}, headers=same)
        assert r.status_code == 200
        photo = r.json()["file"].rsplit("/", 1)[1]
        assert c.get(f"/photos/demo-5in/{photo}").headers["content-type"] == "image/jpeg"
        r = c.post("/api/flights", data={"drone": "demo-5in", "minutes": "2", "outcome": "ok"}, files={"edgetx_log": ("t.csv", b"t\n0\n")}, headers=same)
        assert r.status_code == 200
        assert c.post("/api/parts/d5-frame", json={"tracking": "1Z999AA10123456784", "eta": "2026-02-01"}, headers=same).status_code == 200
        r = c.post("/api/parts/d5-frame/docs", files={"file": ("n.txt", b"hello\n")}, data={"type": "other"}, headers=same)
        assert r.status_code == 200 and c.get(r.json()["url"]).status_code == 200
        # classic pages and Web Serial import from the app's own pages
        assert c.post("/classic/drone/demo-5in/issues/add", data={"text": "classic"}, headers={"Origin": lan}).status_code == 303
        dump = (FIXTURE / "configs/demo-5in/2026-01-10_183000.txt").read_text().replace("crashflip_rate = 12", "crashflip_rate = 14")
        r = c.post("/snapshot/import", data={"text": dump, "note": "web serial"}, headers={"Origin": lan, "HX-Request": "true"})
        assert r.status_code == 200 and "Saved" in r.text
        # the host CLI and the MCP server: no Origin, no token
        dump = dump.replace("crashflip_rate = 14", "crashflip_rate = 16")
        time.sleep(1.1)   # snapshot files are named to the second
        r = c.post("/api/snapshot/import", json={"text": dump, "note": "host cli"})
        assert r.status_code == 200 and r.json()["ok"] and not r.json()["skipped"], r.text
        assert c.post("/api/repairs/R-0001/log", json={"text": "from mcp"}).json()["ok"]
        j = c.post("/api/snapshot", json={"note": "usb"}).json()                                     # runs /bin/false, as today
        job = c.app.state.ctx.runner.wait(c.app.state.ctx.runner.get(j["job"]), 10)
        assert job.done and job.returncode == 1
        # and the new protection applies here too
        assert c.post("/api/drones/demo-5in/issues", json={"text": "x"}, headers={"Origin": EVIL}).status_code == 403
    assert clean(vault_dir)


def test_allowed_hosts(vault_dir, tmp_path):
    with mk(vault_dir, tmp_path, base_url="http://fleet.test", allowed_hosts=["fleet.test"]) as c:
        assert c.get("/healthz").status_code == 200
        assert c.get("/healthz", headers={"Host": "rebound.example"}).status_code == 400


# ---- cross-site requests (no token involved) ---------------------------------------------------------

def test_cross_origin_writes_are_refused_without_a_token(client, vault_dir):
    before = commits(vault_dir)
    note = vault_dir / "Demo 5in - Kestrel.md"
    for headers in ({"Origin": EVIL}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"},
                    {"Origin": "http://testserver.evil.example"}, {"Origin": "http://testserver:9999"},
                    {"Sec-Fetch-Site": "cross-site", "Origin": "http://testserver"},
                    {"Sec-Fetch-Site": "same-site"}, {"Referer": EVIL + "/page"}):
        r = client.post("/drone/demo-5in/issues/add", data={"text": "planted"}, headers=headers, follow_redirects=False)
        assert r.status_code == 403, headers
        r = client.post("/classic/drone/demo-5in/issues/add", data={"text": "planted"}, headers=headers, follow_redirects=False)
        assert r.status_code == 403, headers
        r = client.post("/api/drones/demo-5in/issues", json={"text": "planted"}, headers=headers)
        assert r.status_code == 403 and "cross-site" in r.json()["error"], headers
    r = client.post("/drone/demo-5in/photos", files={"photo": ("x.jpg", JPEG, "image/jpeg")}, headers={"Origin": EVIL},
                    follow_redirects=False)
    assert r.status_code == 403
    for method in ("put", "patch", "delete"):
        assert getattr(client, method)("/api/parts/d5-frame/docs/x", headers={"Origin": EVIL}).status_code == 403
    assert "planted" not in note.read_text() and commits(vault_dir) == before and not (vault_dir / "photos").exists()
    # reads are not affected
    assert client.get("/api/fleet", headers={"Origin": EVIL}).status_code == 200


def test_same_origin_and_headerless_writes_work(client, vault_dir):
    note = vault_dir / "Demo 5in - Kestrel.md"
    r = client.post("/drone/demo-5in/issues/add", data={"text": "same origin"}, headers={"Origin": "http://testserver"},
                    follow_redirects=False)
    assert r.status_code == 303
    r = client.post("/api/drones/demo-5in/issues", json={"text": "fetch"},                      # the SPA: same-origin fetch
                    headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200
    r = client.post("/api/drones/demo-5in/photos", files={"photo": ("p.png", b"fixture")},   # the SPA: multipart upload
                    headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200
    r = client.post("/api/drones/demo-5in/issues", json={"text": "no origin"})                # MCP / CLI: no Origin at all
    assert r.status_code == 200
    r = client.post("/api/drones/demo-5in/issues", json={"text": "old browser"}, headers={"Referer": "http://testserver/x"})
    assert r.status_code == 200
    text = note.read_text()
    assert all(f"- [ ] {t}" in text for t in ("same origin", "fetch", "no origin", "old browser"))


def test_origin_matching_details(vault_dir, tmp_path):
    with mk(vault_dir, tmp_path, base_url="https://fleet.test") as c:
        ok = lambda h: c.post("/api/drones/demo-10in/issues", json={"text": "x"}, headers=h).status_code  # noqa: E731
        assert ok({"Origin": "https://fleet.test"}) == 200
        assert ok({"Origin": "https://FLEET.test:443"}) == 200        # default port and case do not matter
        assert ok({"Origin": "https://fleet.test:8443"}) == 403
        assert ok({"Origin": "https://fleet.test.evil.example"}) == 403
        assert ok({"Origin": "https://user@fleet.test"}) == 403
    s = make_settings(vault_dir, tmp_path, base_url="https://public.example", allow_no_token=True)
    with TestClient(create_app(s), base_url="http://10.1.2.3:8787") as c:   # behind a proxy that rewrites Host
        assert c.post("/api/drones/demo-10in/issues", json={"text": "y"}, headers={"Origin": "https://public.example"}).status_code == 200
        assert c.post("/api/drones/demo-10in/issues", json={"text": "z"}, headers={"Origin": EVIL}).status_code == 403


def test_cross_origin_is_refused_even_with_a_valid_token(token_client):
    h = {"Authorization": "Bearer s3cret"}
    assert token_client.post("/api/drones/demo-5in/issues", json={"text": "ok"}, headers=h).status_code == 200
    r = token_client.post("/api/drones/demo-5in/issues", json={"text": "no"}, headers={**h, "Origin": EVIL})
    assert r.status_code == 403
    # an MCP-style client: bearer token, no Origin, JSON and multipart
    r = token_client.post("/api/parts/d5-frame/docs", files={"file": ("n.txt", b"hello\n")}, data={"type": "other"}, headers=h)
    assert r.status_code == 200 and r.json()["ok"]
    assert token_client.post("/api/drones/demo-5in/issues", json={"text": "no token"}).status_code == 401


def test_security_headers(client):
    r = client.get("/")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in r.headers["content-security-policy"] and "form-action 'self'" in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "same-origin"
    for path in ("/api/fleet", "/static/style.css", "/healthz", "/nope"):
        assert client.get(path).headers["x-content-type-options"] == "nosniff", path


# ---- uploads -------------------------------------------------------------------------------------------

def test_classic_photo_upload_is_validated_like_the_api(client, vault_dir, monkeypatch):
    for name, data in (("x.html", b"<script>alert(1)</script>"), ("x.svg", b"<svg onload=alert(1)/>"), ("x.HTM", b"<b>"),
                       ("x.js", b"alert(1)"), ("x", JPEG), ("x.jpg.html", JPEG)):
        for prefix in ("", "/classic"):
            r = client.post(f"{prefix}/drone/demo-5in/photos", files={"photo": (name, data, "image/jpeg")})
            assert r.status_code == 400, (prefix, name)
        assert client.post("/api/drones/demo-5in/photos", files={"photo": (name, data, "image/jpeg")}).status_code == 400
        with pytest.raises(BadInput):
            Vault(vault_dir).add_photo("demo-5in", name, data)
    assert not (vault_dir / "photos").exists() and clean(vault_dir)
    from app.routes import drones
    monkeypatch.setattr(drones, "UPLOAD_MAX_BYTES", 64)
    r = client.post("/drone/demo-5in/photos", files={"photo": ("big.jpg", JPEG * 4, "image/jpeg")})
    assert r.status_code == 400 and "larger than" in r.text
    assert client.post("/drone/demo-5in/photos", files={"photo": ("ok.jpg", JPEG, "image/jpeg")}, follow_redirects=False).status_code == 303
    assert client.post("/drone/nope/photos", files={"photo": ("ok.jpg", JPEG, "image/jpeg")}).status_code == 404
    assert client.post("/drone/../photos", files={"photo": ("ok.jpg", JPEG, "image/jpeg")}).status_code == 404
    monkeypatch.setattr(V, "UPLOAD_MAX_BYTES", 8)
    with pytest.raises(BadInput, match="larger than"):
        Vault(vault_dir).add_photo("demo-5in", "big.jpg", JPEG)


def test_classic_flight_attachments_are_validated_and_cannot_overwrite_flight_yaml(client, vault_dir, monkeypatch):
    form = {"drone": "demo-5in", "minutes": "3", "outcome": "ok"}
    for field, name in (("blackbox", "flight.yaml"), ("blackbox", "x.html"), ("blackbox", "log.csv"),
                        ("edgetx_log", "flight.yaml"), ("edgetx_log", "log.bbl"), ("edgetx_log", "x.svg"), ("blackbox", "noext")):
        for prefix in ("", "/classic"):
            r = client.post(f"{prefix}/flights", data=form, files={field: (name, b"drone: hacked\n")})
            assert r.status_code == 400, (prefix, field, name)
    assert not (vault_dir / "flights").exists() and clean(vault_dir)
    v = Vault(vault_dir)
    for name in ("flight.yaml", "FLIGHT.YAML", "../flight.yaml", "x.html", "a.yaml", "evil"):
        with pytest.raises(BadInput):
            v.add_flight("demo-5in", None, 60, None, "ok", attachments={name: b"drone: hacked\n"})
    with pytest.raises(BadInput, match="both named"):
        v.add_flight("demo-5in", None, 60, None, "ok", attachments={"a/log.bbl": b"1", "b/log.bbl": b"2"})
    from app.routes import flights
    monkeypatch.setattr(flights, "UPLOAD_MAX_BYTES", 16)
    r = client.post("/flights", data=form, files={"blackbox": ("log.bbl", b"x" * 64)})
    assert r.status_code == 400 and "larger than" in r.text
    monkeypatch.setattr(flights, "UPLOAD_MAX_BYTES", 1024)
    r = client.post("/flights", data=form, files={"blackbox": ("log.bbl", b"BBL"), "edgetx_log": ("tx.csv", b"t\n0\n")}, follow_redirects=False)
    assert r.status_code == 303
    d = next((vault_dir / "flights" / "demo-5in").iterdir())
    assert sorted(p.name for p in d.iterdir()) == ["flight.yaml", "log.bbl", "tx.csv"]
    assert "drone: demo-5in" in (d / "flight.yaml").read_text() and clean(vault_dir)


def test_request_bodies_are_capped_while_streaming(vault_dir, tmp_path, monkeypatch):
    import app.main as appmain
    monkeypatch.setattr(appmain, "MAX_REQUEST_BYTES", 4096)
    with mk(vault_dir, tmp_path) as c:
        big = b"x" * 10000
        r = c.post("/drone/demo-5in/photos", files={"photo": ("big.jpg", big, "image/jpeg")})   # declared length
        assert r.status_code == 413

        sent = 0

        def chunks():
            nonlocal sent
            for _ in range(200):
                sent += 1024
                yield b"y" * 1024
        r = c.post("/api/snapshot/import", content=chunks(), headers={"content-type": "application/json"})  # chunked, no length
        assert r.status_code == 413 and "larger than" in r.json()["error"]
        r = c.post("/flights", content=chunks(), headers={"content-type": "multipart/form-data; boundary=x"})
        assert r.status_code == 413
        assert c.post("/api/drones/demo-5in/issues", json={"text": "small bodies still work"}).status_code == 200
    assert not (vault_dir / "photos").exists()


# ---- serving user files ---------------------------------------------------------------------------

def test_user_files_are_served_with_fixed_types_and_never_as_html(client, vault_dir):
    r = client.post("/drone/demo-5in/photos", files={"photo": ("bench.jpg", JPEG, "image/jpeg")}, follow_redirects=False)
    name = r.headers["location"].split("photos/demo-5in/")[1].split("&")[0]
    for prefix in ("", "/classic"):
        r = client.get(f"{prefix}/photos/demo-5in/{name}")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content == JPEG
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["content-disposition"].startswith("inline")
        assert "sandbox" in r.headers["content-security-policy"] and "default-src 'none'" in r.headers["content-security-policy"]
    # files that got into the vault some other way (an old upload, a sync) are downloads, never pages
    stray = vault_dir / "photos" / "demo-5in"
    (stray / "old.html").write_text("<script>alert(document.domain)</script>")
    (stray / "old.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>")
    for n in ("old.html", "old.svg"):
        r = client.get(f"/photos/demo-5in/{n}")
        assert r.status_code == 200 and r.headers["content-type"] == "application/octet-stream"
        assert r.headers["content-disposition"].startswith("attachment") and r.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in r.headers["content-security-policy"]
    # flight attachments are downloads
    r = client.post("/flights", data={"drone": "demo-5in", "minutes": "1", "outcome": "ok"},
                    files={"blackbox": ("log.txt", b"<html>not a page</html>")}, follow_redirects=False)
    loc = r.headers["location"].split("?")[0]
    for prefix in ("", "/classic"):
        r = client.get(f"{prefix}{loc}/log.txt")
        assert r.status_code == 200 and r.headers["content-type"] == "application/octet-stream"
        assert r.headers["content-disposition"].startswith("attachment") and r.headers["x-content-type-options"] == "nosniff"
    # symlinks out of the folder are not followed
    (stray / "link.jpg").symlink_to(vault_dir / "fleet.json")
    assert client.get("/photos/demo-5in/link.jpg").status_code == 404
    assert "link.jpg" not in client.get("/api/drones/demo-5in/workspace").json()["photos"]
    # configured drone files (fleet.json "files") follow the same rule
    doc = vault_dir / "wiring.html"
    doc.write_text("<script>1</script>")
    import json
    data = json.loads((vault_dir / "fleet.json").read_text())
    data["demo-5in"]["files"] = [{"label": "wiring", "path": "wiring.html"}]
    (vault_dir / "fleet.json").write_text(json.dumps(data))
    r = client.get("/drone/demo-5in/files/0")
    assert r.status_code == 200 and r.headers["content-type"] == "application/octet-stream" and r.headers["content-disposition"].startswith("attachment")
    # raw config dumps are text/plain with nosniff
    r = client.get("/drone/demo-5in/config/2026-01-10_183000.txt")
    assert r.headers["content-type"].startswith("text/plain") and r.headers["x-content-type-options"] == "nosniff"


# ---- path traversal, through a real uvicorn on loopback -------------------------------------------------

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def raw(port: int, method: str, path: str, headers: dict | None = None, body: bytes | None = None) -> tuple[int, dict, bytes]:
    """One HTTP request with the path sent exactly as written (like `curl --path-as-is`)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        conn.close()


def multipart(fields: dict, files: dict) -> tuple[bytes, str]:
    b = "----fleettestboundary"
    out = b""
    for k, v in fields.items():
        out += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for k, (name, data) in files.items():
        out += f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode() + data + b"\r\n"
    return out + f"--{b}--\r\n".encode(), f"multipart/form-data; boundary={b}"


class Live:
    def __init__(self, port: int, vault: Path, proc: subprocess.Popen):
        self.port, self.vault, self.proc = port, vault, proc
        self.origin = f"http://127.0.0.1:{port}"


def start_live(vault: Path, tmp: Path, **env) -> Live:
    port = free_port()
    base = {k: v for k, v in os.environ.items() if not k.startswith("FLEET_")}
    proc = subprocess.Popen([sys.executable, "-m", "app"], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            env={**base, "FLEET_VAULT": str(vault), "FLEET_DB": str(tmp / "live.sqlite"), "FLEET_PORT": str(port), **env})
    for _ in range(150):
        time.sleep(0.1)
        if proc.poll() is not None:
            break
        try:
            if raw(port, "GET", "/healthz")[0] == 200:
                return Live(port, vault, proc)
        except OSError:
            pass
    proc.kill()
    raise AssertionError("live server did not start:\n" + (proc.stdout.read() if proc.stdout else ""))


def stop_live(live: Live) -> None:
    live.proc.terminate()
    try:
        live.proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        live.proc.kill()
        live.proc.wait()


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    """`python -m app` on 127.0.0.1 with a vault that has photos/, flights/ and secrets to aim at."""
    tmp = tmp_path_factory.mktemp("live")
    vault = make_vault(tmp)
    (vault / "secret.txt").write_text("VAULT-ROOT-SECRET\n")
    (tmp / "outside.txt").write_text("OUTSIDE-VAULT-SECRET\n")
    git(vault, "add", "-A")
    git(vault, "commit", "-q", "-m", "secrets to aim at")
    srv = start_live(vault, tmp)
    try:
        body, ctype = multipart({"caption": "probe"}, {"photo": ("probe.jpg", JPEG)})
        status, headers, _ = raw(srv.port, "POST", "/drone/demo-5in/photos", {"Content-Type": ctype, "Origin": srv.origin}, body)
        assert status == 303, status
        body, ctype = multipart({"drone": "demo-5in", "minutes": "1", "outcome": "ok"}, {"blackbox": ("probe.bbl", b"BBL")})
        status, headers, _ = raw(srv.port, "POST", "/flights", {"Content-Type": ctype, "Origin": srv.origin}, body)
        assert status == 303, status
        srv.flight = headers["location"].split("?")[0]
        srv.photo = next((vault / "photos" / "demo-5in").iterdir()).name
        assert (vault / "photos").is_dir() and (vault / "flights").is_dir()
        yield srv
    finally:
        stop_live(srv)


SECRETS = (b"VAULT-ROOT-SECRET", b"OUTSIDE-VAULT-SECRET", b'"demo-5in"', b"[core]", b"multimeter", b"craft_name", b"board_name")

# The first four are the exact requests the review confirmed against the old code (plain and /classic/,
# dot-segments sent as-is, %2E%2E, ..%2F); the rest aim the same tricks at every other file route.
TRAVERSAL = [
    "/photos/../fleet.json",
    "/classic/photos/../fleet.json",
    "/photos/%2E%2E/fleet.json",
    "/photos/..%2Ffleet.json",
    "/classic/photos/%2E%2E/fleet.json",
    "/classic/photos/..%2Ffleet.json",
    "/photos/%2e%2e/fleet.json",
    "/photos/../secret.txt",
    "/photos/demo-5in/..%2F..%2Ffleet.json",
    "/photos/demo-5in/%2E%2E%2F%2E%2E%2Ffleet.json",
    "/photos/demo-5in/..",
    "/photos/./fleet.json",
    "/photos/.git/config",
    "/flights/../../outside.txt",
    "/classic/flights/../../outside.txt",
    "/flights/%2E%2E/%2E%2E/outside.txt",
    "/flights/..%2F..%2Foutside.txt",
    "/flights/../.git/config",
    "/classic/flights/../.git/config",
    "/flights/%2E%2E/.git/config",
    "/flights/..%2F.git/config",
    "/flights/../repairs/R-0001.md",
    "/classic/flights/../repairs/R-0001.md",
    "/flights/..%2Frepairs/R-0001.md",
    "/flights/demo-5in/../../fleet.json",
    "/flights/demo-5in/..%2F..%2Ffleet.json",
    "/flights/demo-5in/../secret.txt",
    "/drone/../config/secret.txt",
    "/classic/drone/../config/secret.txt",
    "/drone/%2E%2E/config/secret.txt",
    "/drone/..%2Fconfig/secret.txt",
    "/drone/demo-5in/config/..%2F..%2Fsecret.txt",
    "/drone/demo-5in/config/%2E%2E%2F%2E%2E%2Fsecret.txt",
    "/drone/../diff?a=secret.txt&b=secret.txt",
    "/api/drones/../diff?a=secret.txt&b=secret.txt",
    "/api/drones/%2E%2E/diff?a=secret.txt&b=secret.txt",
    "/api/lint/..",
    "/api/lint/%2E%2E",
    "/api/drones/../tunes",
    "/api/notes/..%2Fsecret",
    "/note/..%2F..%2Foutside",
    "/api/parts/..%2F..%2Ffleet.json/docs",
    "/static/..%2Ffleet.json",
    "/static/../../fleet.json",
]


@pytest.mark.parametrize("path", TRAVERSAL)
def test_traversal_is_refused_by_the_running_server(live, path):
    status, headers, body = raw(live.port, "GET", path)
    assert status in (400, 404), (path, status, body[:200])
    assert not any(s in body for s in SECRETS), (path, body[:300])


def test_traversal_fixture_is_meaningful(live):
    """The same server does serve the legitimate files, so the 404s above are not vacuous."""
    status, headers, body = raw(live.port, "GET", f"/photos/demo-5in/{live.photo}")
    assert status == 200 and body == JPEG and headers["content-type"] == "image/jpeg" and headers["x-content-type-options"] == "nosniff"
    status, headers, body = raw(live.port, "GET", f"/classic/photos/demo-5in/{live.photo}")
    assert status == 200 and body == JPEG
    status, headers, body = raw(live.port, "GET", live.flight + "/probe.bbl")
    assert status == 200 and body == b"BBL" and headers["content-disposition"].startswith("attachment")
    status, headers, body = raw(live.port, "GET", "/drone/demo-5in/config/2026-01-10_183000.txt")
    assert status == 200 and b"board_name MATEKF722SE" in body
    assert (live.vault / "secret.txt").is_file() and (live.vault.parent / "outside.txt").is_file() and (live.vault / ".git" / "config").is_file()


def test_traversal_through_posts_on_the_running_server(live):
    h = {"Origin": live.origin, "Content-Type": "application/x-www-form-urlencoded"}
    for path, body in (("/drone/../remap", b"snap=secret.txt&target_board=X&uarts=UART1"),
                       ("/api/drones/%2E%2E/remap", b"snap=secret.txt"),
                       ("/drone/demo-5in/remap", b"snap=..%2F..%2Fsecret.txt&target_board=X&uarts=UART1"),
                       ("/api/drones/../checklist/reset", b""),
                       ("/drone/../checklist/add", b"which=preflight&text=x"),
                       ("/api/drones/..%2Fx/checklist/preflight/add", b"text=x")):
        status, _, out = raw(live.port, "POST", path, h, body)
        assert status in (400, 404), (path, status)
        assert not any(s in out for s in SECRETS), path
    assert not (live.vault / "checklists").exists() and not (live.vault.parent / "checklists").exists()
    assert not list(live.vault.parent.glob("*.yaml"))


def test_live_cross_origin_post_is_refused_and_same_origin_works(live):
    body, ctype = multipart({}, {"photo": ("x.jpg", JPEG)})
    n = len(list((live.vault / "photos" / "demo-5in").iterdir()))
    for path in ("/drone/demo-5in/photos", "/classic/drone/demo-5in/photos"):
        status, _, out = raw(live.port, "POST", path, {"Content-Type": ctype, "Origin": EVIL}, body)
        assert status == 403 and b"cross-site" in out
    assert len(list((live.vault / "photos" / "demo-5in").iterdir())) == n
    time.sleep(1.1)   # photo names carry a one-second timestamp
    assert raw(live.port, "POST", "/drone/demo-5in/photos", {"Content-Type": ctype, "Origin": live.origin}, body)[0] == 303
    time.sleep(1.1)
    assert raw(live.port, "POST", "/drone/demo-5in/photos", {"Content-Type": ctype}, body)[0] == 303          # no Origin: CLI
    body, ctype = multipart({}, {"photo": ("x.html", b"<script>alert(1)</script>")})
    assert raw(live.port, "POST", "/drone/demo-5in/photos", {"Content-Type": ctype, "Origin": live.origin}, body)[0] == 400
    assert not [p for p in (live.vault / "photos" / "demo-5in").iterdir() if p.suffix == ".html"]


def test_live_token_instance_accepts_bearer_from_a_headerless_client(tmp_path):
    vault = make_vault(tmp_path)
    srv = start_live(vault, tmp_path, FLEET_TOKEN="live-token")
    try:
        assert raw(srv.port, "GET", "/api/fleet")[0] == 401
        assert raw(srv.port, "GET", "/api/fleet", {"Authorization": "Bearer live-token"})[0] == 200
        status, _, out = raw(srv.port, "POST", "/api/drones/demo-5in/issues",
                             {"Authorization": "Bearer live-token", "Content-Type": "application/json"}, b'{"text": "via mcp"}')
        assert status == 200 and b'"ok":true' in out.replace(b" ", b"")
        status, _, _ = raw(srv.port, "POST", "/api/drones/demo-5in/issues",
                           {"Authorization": "Bearer live-token", "Content-Type": "application/json", "Origin": EVIL}, b'{"text": "x"}')
        assert status == 403
        status, headers, _ = raw(srv.port, "GET", "/")
        assert status == 303 and headers["location"].startswith("/login?next=")
    finally:
        stop_live(srv)


# ---- vault layer: keys and paths ------------------------------------------------------------------

def test_file_lookups_validate_the_drone_key_first(vault: Vault):
    for key in ("..", "../configs", ".", "", "nope", ".git", "demo-5in/..", "demo-5in/../demo-3in"):
        for call in (lambda: vault.snapshots(key), lambda: vault.latest_dump(key), lambda: vault.photos(key),
                     lambda: vault.snapshot_path(key, "2026-01-10_183000.txt"), lambda: vault.photo_file(key, "x.jpg"),
                     lambda: vault.flight_file(key, "d", "f"), lambda: vault.checklist(key),
                     lambda: vault.add_checklist_item(key, "preflight", "x"), lambda: vault.reset_preflight(key),
                     lambda: vault.toggle_checklist(key, "preflight", 0)):
            with pytest.raises(NotFound):
                call()
    for name in ("../fleet.json", "..", ".hidden.txt", "a/b.txt", "x.yaml", ""):
        with pytest.raises(NotFound):
            vault.snapshot_path("demo-5in", name)
        with pytest.raises(NotFound):
            vault.photo_file("demo-5in", name)
        with pytest.raises(NotFound):
            vault.flight_file("demo-5in", name, "flight.yaml")
    assert vault.note_by_stem("../outside") is None and vault.note_by_stem(".git/config") is None and vault.note_by_stem("") is None
    assert not (vault.path / "checklists").exists() and clean(vault.path)
    # a symlinked snapshot or config directory is not followed out of the vault
    (vault.path / "configs" / "demo-5in" / "2099-01-01_000000.txt").symlink_to(vault.path / "fleet.json")
    with pytest.raises(NotFound):
        vault.snapshot_path("demo-5in", "2099-01-01_000000.txt")
    assert len(vault.snapshots("demo-5in")) == 2


def test_checklist_routes_validate_the_drone_key(client, vault_dir):
    for path, kw in (("/api/drones/nope/checklist/preflight/add", {"json": {"text": "x"}}),
                     ("/api/drones/nope/checklist/reset", {}),
                     ("/drone/nope/checklist/add", {"data": {"which": "preflight", "text": "x"}}),
                     ("/drone/nope/checklist/reset", {})):
        assert client.post(path, **kw).status_code == 404, path
    assert not (vault_dir / "checklists").exists() and clean(vault_dir)


def test_fleet_json_missing_or_broken(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with mk(empty, tmp_path, tool=None) as c:               # a brand-new, non-git directory
        r = c.get("/")
        assert r.status_code == 200 and "No drones yet" in r.text and "fleet.json" in r.text
        r = c.get("/setup")
        assert r.status_code == 200 and "missing" in r.text and "not a git repo" in r.text
        assert c.get("/api/fleet").json()["drones"] == [] and c.get("/api/setup").json()["fleet_json"] is False
        for page in ("/parts", "/repairs", "/batteries", "/flights", "/sites", "/shopping", "/spend", "/qr", "/snapshot", "/search?q=x"):
            assert c.get(page).status_code == 200, page
        assert c.get("/drone/anything").status_code == 404
    for bad, word in (("{not json", "cannot be read"), ("[1, 2]", "must be a JSON object"), ('{"a/b": {}}', "may only use"),
                      ('{"..": {}}', "may only use"), ('{"ok": 5}', "must be an object"),
                      ('{"ok": {"note": "../../etc/passwd"}}', "inside the vault"), ('{"ok": {"note": "/etc/passwd"}}', "inside the vault")):
        (empty / "fleet.json").write_text(bad)
        with mk(empty, tmp_path, tool=None) as c:
            r = c.get("/")
            assert r.status_code == 500 and word in r.text and "Traceback" not in r.text and "<html" in r.text, bad
            assert word in c.get("/api/fleet").json()["error"]
    (empty / "fleet.json").write_text('{"solo": {"name": "Solo"}}')          # the smallest useful fleet.json
    with mk(empty, tmp_path, tool=None) as c:
        assert "Solo" in c.get("/").text and c.get("/drone/solo").status_code == 200
        assert c.post("/api/drones/solo/issues", json={"text": "first"}).status_code == 200
    assert "- [ ] first" in (empty / "solo.md").read_text()


# ---- auth details -----------------------------------------------------------------------------------

def test_login_cookie_is_derived_and_secure_over_https(vault_dir, tmp_path):
    with mk(vault_dir, tmp_path, token="s3cret") as c:
        r = c.post("/login", data={"token": "s3cret", "next": "/parts"})
        sc = r.headers["set-cookie"]
        assert r.status_code == 303 and "s3cret" not in sc and "HttpOnly" in sc and "SameSite=lax" in sc and "secure" not in sc.lower()
        assert len(r.cookies["fleet_token"]) == 64
    with mk(vault_dir, tmp_path, base_url="https://testserver", token="s3cret") as c:
        assert "; secure" in c.post("/login", data={"token": "s3cret"}).headers["set-cookie"].lower()
    proxied = create_app(make_settings(vault_dir, tmp_path, token="s3cret", base_url="https://fleet.example"))
    with TestClient(proxied, follow_redirects=False) as c:   # TLS terminated by a proxy in front
        assert "; secure" in c.post("/login", data={"token": "s3cret"}).headers["set-cookie"].lower()
    with mk(vault_dir, tmp_path, token="s3cret") as c:    # odd header bytes are a 401, not a crash
        assert c.get("/api/fleet", headers={"Authorization": b"Bearer caf\xe9"}).status_code == 401
        assert c.get("/api/fleet", headers={"X-Fleet-Token": b"\xff\xfe"}).status_code == 401
        assert c.get("/api/fleet", headers={"X-Fleet-Token": "s3cret"}).status_code == 200


def test_wrong_tokens_are_rate_limited(vault_dir, tmp_path):
    app = create_app(make_settings(vault_dir, tmp_path, token="s3cret"))
    with TestClient(app, follow_redirects=False) as c:
        for i in range(10):
            assert c.post("/login", data={"token": f"guess-{i}"}).status_code == 401
        r = c.post("/login", data={"token": "guess-10"})
        assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
        assert c.post("/login", data={"token": "s3cret"}).status_code == 429          # no oracle while limited
        assert c.get("/api/fleet", headers={"Authorization": "Bearer s3cret"}).status_code == 429
        assert c.get("/healthz").status_code == 200 and c.get("/login").status_code == 200
    with TestClient(app, follow_redirects=False, client=("10.9.8.7", 4000)) as other:   # other addresses are unaffected
        assert other.post("/login", data={"token": "s3cret"}).status_code == 303
    app.state.ctx.limiter.window = 0.05
    time.sleep(0.1)
    with TestClient(app, follow_redirects=False) as c:
        assert c.post("/login", data={"token": "s3cret"}).status_code == 303          # the window passes
    # guesses through the API headers and through a forged cookie count too
    app2 = create_app(make_settings(vault_dir, tmp_path, token="s3cret"))
    with TestClient(app2, follow_redirects=False) as c:
        for i in range(5):
            assert c.get("/api/fleet", headers={"Authorization": f"Bearer g{i}"}).status_code == 401
            assert c.get("/api/fleet", headers={"X-Fleet-Token": f"g{i}"}).status_code == 401
        assert c.get("/api/fleet", headers={"Authorization": "Bearer s3cret"}).status_code == 429
        assert c.get("/api/fleet").status_code == 401                                 # no credentials: not a guess
    app3 = create_app(make_settings(vault_dir, tmp_path, token="s3cret"))
    with TestClient(app3, follow_redirects=False) as c:
        c.cookies.set("fleet_token", "0" * 64)
        r = c.get("/parts")
        assert r.status_code == 303 and "fleet_token=" in r.headers.get("set-cookie", "")   # stale cookie is cleared
        assert app3.state.ctx.limiter.retry_after("testclient") == 0 and len(app3.state.ctx.limiter._fails["testclient"]) == 1


def test_exempt_paths_match_exactly(token_client):
    for path in ("/loginx", "/login/", "/login/../api/fleet", "/healthzz", "/healthz/x", "/staticx/style.css",
                 "/static", "/api/fleet"):
        r = token_client.get(path)
        assert r.status_code in (303, 401), (path, r.status_code)
    assert token_client.get("/static/..%2Fapi/fleet").status_code in (303, 401, 404)
    assert token_client.get("/login").status_code == 200 and token_client.get("/healthz").status_code == 200
    assert token_client.get("/static/style.css").status_code == 200


def test_vault_path_is_hidden_until_signed_in(token_client, vault_dir):
    for r in (token_client.get("/login"), token_client.post("/login", data={"token": "nope"}), token_client.put("/login")):
        assert str(vault_dir) not in r.text and "vault:" not in r.text, r.status_code
    assert token_client.post("/login", data={"token": "s3cret"}).status_code == 303
    assert str(vault_dir) in token_client.get("/setup").text


def test_login_next_is_quoted_and_validated(token_client):
    r = token_client.get("/parts?status=ordered&drone=demo-5in")
    assert r.headers["location"] == "/login?next=/parts%3Fstatus%3Dordered%26drone%3Ddemo-5in"
    form = token_client.get(r.headers["location"]).text
    assert 'name="next" value="/parts?status=ordered&amp;drone=demo-5in"' in form
    for bad in ("https://evil.example/", "//evil.example", "/\\evil.example", "javascript:alert(1)", "evil"):
        assert 'name="next" value="/"' in token_client.get("/login", params={"next": bad}).text, bad
        r = token_client.post("/login", data={"token": "s3cret", "next": bad})
        assert r.status_code == 303 and r.headers["location"] == "/", bad


# ---- redirects ----------------------------------------------------------------------------------------

def test_next_parameters_cannot_redirect_off_site(client, vault_dir):
    def loc(path, **data):
        r = client.post(path, data=data, follow_redirects=False)
        assert r.status_code == 303, (path, r.status_code, r.text[:200])
        return r.headers["location"]
    bad = ("https://evil.example/x", "//evil.example/x", "/\\evil.example", "http:evil.example", "\tjavascript:alert(1)")
    client.post("/parts", data={"name": "Redirect probe", "category": "other", "status": "ordered"})
    pid = "redirect-probe"
    for nxt in bad:
        assert loc(f"/parts/{pid}/install", drone="demo-5in", next=nxt).startswith(f"/parts/{pid}?"), nxt
        assert loc(f"/parts/{pid}/move", to="spares", next=nxt).startswith(f"/parts/{pid}?"), nxt
        assert loc(f"/parts/{pid}/receive", next=nxt).startswith(f"/parts/{pid}?"), nxt
        assert loc("/batteries/6S-1300-A/event", event="charged", next=nxt).startswith("/batteries/6S-1300-A?"), nxt
    assert loc(f"/parts/{pid}/receive", next="/shopping").startswith("/shopping?")
    # adopt: `next`, then a same-host Referer, else "/"
    index = vault_dir / "Index.md"
    for nxt, referer, want in (("https://evil.example/", None, "/?"), ("//evil.example", None, "/?"), ("", None, "/?"),
                               ("", "http://testserver/drone/demo-5in?tab=issues", "/drone/demo-5in?tab=issues&"),
                               ("//evil.example", "http://testserver/setup", "/setup?"), ("/setup", None, "/setup?")):
        index.write_text(index.read_text() + "edit\n")
        r = client.post("/vault/adopt", data={"file": "Index.md", "next": nxt}, headers={"Referer": referer} if referer else {},
                        follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith(want), (nxt, referer, r.headers["location"])
    # a form posted from another site's page (foreign Referer, no Origin) is refused outright
    index.write_text(index.read_text() + "edit\n")
    r = client.post("/vault/adopt", data={"file": "Index.md"}, headers={"Referer": "https://evil.example/page"}, follow_redirects=False)
    assert r.status_code == 403 and "location" not in r.headers and "Index.md" in Vault(vault_dir).dirty_files()
    # the dirty-file error page never offers an off-site return address
    (vault_dir / "Demo whoop.md").write_text("dirty\n")
    r = client.post("/drone/demo-whoop/issues/add", data={"text": "x"}, headers={"Referer": "http://testserver/drone/demo-whoop"})
    assert r.status_code == 409 and "Adopt" in r.text


# ---- adopt ---------------------------------------------------------------------------------------------

def test_adopt_takes_one_file_inside_the_vault(client, vault, vault_dir):
    (vault_dir / "Index.md").write_text((vault_dir / "Index.md").read_text() + "edit\n")
    (vault_dir / "Demo whoop.md").write_text("also dirty\n")
    (vault_dir / "newdir").mkdir()
    (vault_dir / "newdir" / "a.md").write_text("x\n")
    before = commits(vault_dir)
    for rel in (".", "./", "", "newdir", "newdir/", "configs", ".git", ".git/config", "/etc/passwd", "../x", "a/../../x", "*", ":(glob)**"):
        r = client.post("/vault/adopt", data={"file": rel})
        assert r.status_code in (400, 404), (rel, r.status_code)
        assert client.post("/api/setup/adopt", json={"file": rel}).status_code == 400, rel
        with pytest.raises((BadInput, NotFound)):
            vault.adopt(rel)
    assert client.post("/api/setup/adopt", json={"file": ["Index.md"]}).status_code == 400
    assert commits(vault_dir) == before
    assert sorted(vault.dirty_files()) == ["Demo whoop.md", "Index.md", "newdir/a.md"]
    assert client.post("/api/setup/adopt", json={"file": "Index.md"}).json() == {"committed": True}
    assert commits(vault_dir) == before + 1 and sorted(vault.dirty_files()) == ["Demo whoop.md", "newdir/a.md"]   # only that file
    assert vault.adopt("newdir/a.md") and vault.dirty_files() == ["Demo whoop.md"]
    # names with glob characters are taken literally
    (vault_dir / "odd [x] *.md").write_text("x\n")
    assert vault.adopt("odd [x] *.md") and vault.dirty_files() == ["Demo whoop.md"]


# ---- parts: links and editable fields -----------------------------------------------------------------

def test_part_urls_must_be_http(client, vault, vault_dir):
    for url in ("javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,<script>1</script>", "file:///etc/passwd",
                "vbscript:x", " javascript:alert(1)", "//evil.example", "https://ok.example/ x"):
        assert client.post("/parts", data={"name": "Bad link", "category": "other", "url": url}).status_code == 400, url
        assert client.post("/api/parts", json={"name": "Bad link", "category": "other", "url": url}).status_code == 400, url
        assert client.post("/parts/d5-frame", data={"url": url}).status_code == 400, url
        assert client.post("/api/parts/d5-frame", json={"url": url}).status_code == 400, url
        with pytest.raises(BadInput):
            vault.update_part("d5-frame", {"url": url})
    assert client.post("/api/parts/d5-frame", json={"url": "HTTPS://shop.example/new"}).json()["ok"]
    assert vault.part("d5-frame")["url"] == "HTTPS://shop.example/new"
    # a link that was typed straight into parts.yaml is shown as text, never as a clickable script link
    p = vault_dir / "parts.yaml"
    p.write_text(p.read_text().replace("url: https://shop.example/esc/65a", "url: javascript:alert(document.domain)"))
    for page in ("/parts", "/parts/d10-esc-4in1", "/shopping"):
        text = client.get(page).text
        assert 'href="javascript:' not in text and "href='javascript:" not in text, page


def test_api_part_update_accepts_known_fields_only(client, vault, vault_dir):
    before = (vault_dir / "parts.yaml").read_text()
    for body in ({"__proto__": 1}, {"notes": "x", "evil_key": "y"}, {"history": [], "x": 1}, {"name": {"nested": 1}},
                 {"notes": ["a"]}, {"components": "not a mapping"}, {"status": "bogus"}, {"drone": "unknown-drone"}):
        r = client.post("/api/parts/d5-frame", json=body)
        assert r.status_code == 400, body
    assert (vault_dir / "parts.yaml").read_text() == before
    assert "evil_key" in client.post("/api/parts/d5-frame", json={"evil_key": 1}).json()["error"]
    # everything the UI and the MCP tool send keeps working; read-only keys from a GET are ignored
    whole = client.get("/api/parts/d5-frame").json()
    assert client.post("/api/parts/d5-frame", json={**whole, "notes": "round trip"}).json()["ok"]
    r = client.post("/api/parts/d5-frame", json={"status": "ordered", "order": "A-123", "tracking": "1Z999AA10123456784",
                                                 "eta": "2026-02-01", "received": "2026-02-02", "qty": 2, "price": 10, "vendor": 7})
    assert r.json()["ok"]
    p = vault.part("d5-frame")
    assert p["order"] == "A-123" and p["notes"] == "round trip" and p["vendor"] == "7" and p["qty"] == 2 and p["received"] == "2026-02-02"
    assert not {"_index", "any_drone", "total", "tracking_url"} & set(vault.parts_raw()[0].keys())
    assert client.post("/api/parts/d5-frame", json={"order": ""}).json()["ok"] and "order" not in vault.part("d5-frame")


# ---- host snapshot tool -------------------------------------------------------------------------------

def test_snapshot_port_is_an_allow_list_and_tool_is_optional(client, vault_dir, tmp_path):
    for port in ("/etc/passwd", "--help", "/dev/ttyACM0 --evil", "/dev/sda", "/dev/ttyACM", "../ttyACM0", "/dev/ttyACM0/../sda", "ttyACM0"):
        assert client.post("/snapshot/run", data={"note": "x", "port": port}).status_code == 400, port
        assert client.post("/classic/snapshot/run", data={"port": port}).status_code == 400, port
    assert not client.app.state.ctx.runner.jobs
    from app.snapshot import SnapshotRunner
    r = SnapshotRunner(STUBS / "fleet_ok.sh")
    with pytest.raises(ValueError):
        r.start(port="/etc/shadow")
    job = r.wait(r.start(note="multi\nline  note " + "x" * 500, port="/dev/ttyUSB1"), 10)
    assert job.cmd[-2:] == ["--port", "/dev/ttyUSB1"] and "\n" not in job.cmd[3] and len(job.cmd[3]) <= 300
    assert "Snapshot now" in client.get("/snapshot").text
    # FLEET_TOOL unset (the default) or not executable: no button, and the endpoints refuse
    blocked = tmp_path / "not-executable"
    blocked.write_text("#!/bin/sh\n")
    blocked.chmod(stat.S_IRUSR | stat.S_IWUSR)
    for tool in (None, blocked, tmp_path / "missing", tmp_path):
        with mk(vault_dir, tmp_path, tool=tool) as c:
            page = c.get("/snapshot").text
            assert "Snapshot now" not in page and "ws-read" in page and 'action="/snapshot/import"' in page, tool
            assert c.post("/snapshot/run", data={"note": "x"}).status_code == 400
            assert c.post("/api/snapshot", json={"note": "x"}).status_code == 400
            assert c.get("/api/setup").json()["tool_available"] is False and c.get("/setup").status_code == 200
            assert not c.app.state.ctx.runner.jobs
    assert Settings().tool is None and SnapshotRunner(None).tool_ok is False
    with pytest.raises(ValueError):
        SnapshotRunner(None).start()


# ---- parser robustness ------------------------------------------------------------------------------

def test_crafted_dump_values_do_not_break_pages(client, vault_dir):
    base = (FIXTURE / "configs/demo-5in/2026-01-10_183000.txt").read_text()
    for value in ("abc", "", "-1", "1e3", "٣", "９", "9" * 5000, "0x10", "6; drop", "NaN"):
        d = bfparse.parse_dump(base.replace("set craft_name = Kestrel\n", f"set craft_name = Kestrel\nset gps_rescue_min_sats = {value}\n"))
        items = {i.check: i.level for i in bfparse.lint(d)}
        assert items["gps_rescue_min_sats"] in ("green", "yellow"), value
    assert {i.check: i.level for i in bfparse.lint(bfparse.parse_dump(base + "\nset gps_rescue_min_sats = 7\n"))}["gps_rescue_min_sats"] == "green"
    huge = "9" * 5000
    crafted = (base.replace("set craft_name = Kestrel\n", "set craft_name = Kestrel\nset gps_rescue_min_sats = many\n")
               + f"\n# restore original profile selection\nprofile {huge}\n# restore original rateprofile selection\nrateprofile {huge}\n"
               + f"serial UART{huge} 64 115200 57600 0 115200\nserial {huge} {huge} 1 2 3 4\nserial UART9 -1 x y\naux {huge} {huge} {huge} 1 2 3 4\n"
               + f"adjrange 0 0 {huge} 900 2100 12 1 0 0\nprofile {huge}\nset a = 1\nrateprofile -5\nset b = 2\nfeature\nbeacon\nset\nset =\nset x\n")
    d = bfparse.parse_dump(crafted)
    assert d.active_profile == 0 and bfparse.lint(d) and bfparse.port_map(d) and bfparse.key_settings(d)
    assert bfparse.remap(crafted, "X", ["UART1"], {"rx": "UART1"}).text
    r = client.post("/api/snapshot/import", json={"text": crafted, "drone": "demo-5in"})
    assert r.status_code == 200 and not r.json()["skipped"]
    for page in ("/", "/drone/demo-5in", "/drone/demo-5in?tab=config", "/api/dashboard", "/api/drones/demo-5in", "/api/lint/demo-5in",
                 "/api/drones/demo-5in/workspace", "/drone/demo-5in/remap"):
        assert client.get(page).status_code == 200, page
    # a hand-named snapshot with an impossible timestamp is listed without a time instead of failing the page
    weird = vault_dir / "configs" / "demo-3in" / "2026-13-45_996161.txt"
    weird.write_text(base)
    assert Vault.snapshot_time(weird) is None
    assert client.get("/").status_code == 200 and client.get("/drone/demo-3in?tab=config").status_code == 200


# ---- vault writes: lock and atomic replace --------------------------------------------------------------

def test_concurrent_writes_do_not_lose_updates(vault_dir):
    n = 12
    errors: list[Exception] = []
    start = threading.Barrier(n)

    def work(i: int) -> None:
        try:
            start.wait(timeout=10)
            v = Vault(vault_dir)                       # separate objects, as separate requests would have
            v.add_issue("demo-10in", f"concurrent issue {i}")
            v.add_part({"name": f"Concurrent part {i}", "category": "other"})
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    before = commits(vault_dir)
    threads = [threading.Thread(target=work, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert not errors, errors
    v = Vault(vault_dir)
    note = v.note_text("demo-10in")
    assert all(f"- [ ] concurrent issue {i}" in note for i in range(n))
    assert {f"concurrent-part-{i}" for i in range(n)} <= {p["id"] for p in v.parts()}
    assert commits(vault_dir) == before + 2 * n and clean(vault_dir)
    assert Vault(vault_dir).lock is Vault(vault_dir).lock


def test_concurrent_api_writes(client, vault_dir):
    n = 10
    codes: list[int] = []

    def work(i: int) -> None:
        codes.append(client.post("/api/drones/demo-10in/checklist/preflight/add", json={"text": f"item {i}"}).status_code)
        codes.append(client.post("/api/drones/demo-10in/changelog", json={"text": f"entry {i}"}).status_code)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert codes == [200] * (2 * n)
    v = Vault(vault_dir)
    items = [i["item"] for i in v.checklist("demo-10in")["preflight"]]
    assert all(f"item {i}" in items for i in range(n))
    assert all(f"entry {i}" in v.note_text("demo-10in") for i in range(n)) and clean(vault_dir)


def test_writes_are_atomic_and_leave_no_temp_files(vault: Vault, monkeypatch):
    target = vault.path / "sites.yaml"
    target.chmod(0o640)
    original = target.read_text()
    vault.add_site({"name": "Atomic"})
    assert stat.S_IMODE(target.stat().st_mode) == 0o640 and "atomic" in target.read_text()
    assert not [p for p in vault.path.rglob("*fleet-tmp*")]
    # a crash while writing leaves the old file intact and no partial file behind
    before = target.read_text()

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(V.os, "replace", boom)
    with pytest.raises(OSError):
        vault.add_site({"name": "Never written"})
    monkeypatch.undo()
    assert target.read_text() == before and before != original
    assert not [p for p in vault.path.rglob("*fleet-tmp*")] and clean(vault.path)
    # writes outside the working tree are refused before anything is touched
    for rel in ("../escape.txt", "/tmp/escape.txt", ".git/hooks/pre-commit", "", "a/../../b"):
        with pytest.raises(BadInput):
            vault.write_files({rel: "x"}, "nope")
    assert not (vault.path.parent / "escape.txt").exists() and not (vault.path / ".git" / "hooks" / "pre-commit").exists()


# ---- MCP server ---------------------------------------------------------------------------------------

def test_mcp_instructions_are_generic_and_extendable(tmp_path):
    import app.mcp_server as m
    assert m.load_instructions({}) == m.INSTRUCTIONS and "fleet_status" in m.INSTRUCTIONS
    own = tmp_path / "mine.txt"
    own.write_text("Call me Captain. Never order parts.\n")
    assert m.load_instructions({"FLEET_MCP_INSTRUCTIONS_FILE": str(own)}) == m.INSTRUCTIONS + "\n\nCall me Captain. Never order parts."
    assert m.load_instructions({"FLEET_MCP_INSTRUCTIONS_FILE": str(own), "FLEET_MCP_INSTRUCTIONS_MODE": "replace"}) == \
        "Call me Captain. Never order parts."
    with pytest.raises(SystemExit):
        m.load_instructions({"FLEET_MCP_INSTRUCTIONS_FILE": str(tmp_path / "missing.txt")})


def test_mcp_local_uploads_are_confined_to_one_directory(tmp_path):
    import app.mcp_server as m
    up = tmp_path / "uploads"
    up.mkdir()
    (up / "pinout.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (up / "sub").mkdir()
    (up / "sub" / "manual.pdf").write_bytes(b"%PDF-1.4")
    secret = tmp_path / "id_secret.txt"
    secret.write_text("private key material")
    (up / "link.txt").symlink_to(secret)
    with pytest.raises(m.FleetError, match="disabled"):                       # default: no local paths at all
        m.local_upload(str(up / "pinout.png"), {})
    with pytest.raises(m.FleetError, match="disabled"):
        m.local_upload(str(secret), {"FLEET_MCP_UPLOAD_DIR": "  "})
    env = {"FLEET_MCP_UPLOAD_DIR": str(up)}
    assert m.local_upload("pinout.png", env) == up / "pinout.png"
    assert m.local_upload(str(up / "sub" / "manual.pdf"), env) == up / "sub" / "manual.pdf"
    for bad in (str(secret), "../id_secret.txt", "sub/../../id_secret.txt", "link.txt", str(up), ".", "/etc/passwd", "~/.ssh/id_ed25519"):
        with pytest.raises(m.FleetError, match="inside the upload directory|no such file"):
            m.local_upload(bad, env)
    with pytest.raises(m.FleetError, match="no such file"):
        m.local_upload("missing.png", env)
    # the tool itself refuses a local path by default, before any request is made
    with pytest.raises(m.FleetError, match="disabled"):
        m.add_doc(part_id="d5-frame", path=str(secret), filename="notes.txt")


# ---- the shipped example vault ---------------------------------------------------------------------

def test_example_vault_works_out_of_the_box(tmp_path):
    src = ROOT / "examples" / "vault"
    dst = tmp_path / "vault"
    shutil.copytree(src, dst)
    v = Vault(dst)
    assert v.validate_parts() == [] and v.drone_keys() == ["demo-5in", "demo-whoop"] and not v.is_git
    for rel in ("parts.yaml", "batteries.yaml", "sites.yaml"):
        text = (dst / rel).read_text()
        assert V.yaml_dumps(V.yaml_loads(text)) == text, rel
    assert v.repair("R-0001").drone == "demo-5in" and all(p in {x["id"] for x in v.parts()} for p in v.repair("R-0001").parts)
    git(dst, "init", "-q", "-b", "main")
    git(dst, "add", "-A")
    git(dst, "commit", "-q", "-m", "start from the example vault")
    with mk(dst, tmp_path, tool=None, follow=True) as c:
        for page in ("/", "/drone/demo-5in", "/drone/demo-5in?tab=config", "/drone/demo-whoop", "/parts", "/parts/spare-fc-f722",
                     "/repairs", "/repairs/R-0001", "/batteries", "/batteries/6S-1300-A", "/sites", "/shopping", "/spend", "/qr",
                     "/setup", "/snapshot", "/note/Index", "/note/Demo radio", "/search?q=regulator", "/api/fleet", "/api/dashboard"):
            r = c.get(page)
            assert r.status_code == 200, (page, r.text[:200])
        assert "GROUNDED" in c.get("/").text and "All seed files present" in c.get("/setup").text
        assert c.post("/api/drones/demo-5in/changelog", json={"text": "first edit"}).status_code == 200
    assert clean(dst) and "first edit" in (dst / "Demo 5in - Kestrel.md").read_text()
