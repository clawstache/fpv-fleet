"""The built-in pages as the whole UI: reference docs on part and drone pages (list, type filter,
upload, file, delete), saved tuning sessions (read-only), the link out to blackbox analysis, and the
smaller pages and forms that used to exist only in the optional single-page UI.

File routes are also exercised through a real uvicorn on loopback, with paths sent exactly as written."""
from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import tunes, web
from app.main import create_app
from app.routes import docs as docs_routes
from app.vault import NotFound, Vault
from tests.conftest import git, make_settings, make_vault
from tests.test_security import SECRETS, multipart, raw, start_live, stop_live

EVIL = "https://evil.example"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 32
FC, ESC, DRONE = "d5-fc-f722", "d5-esc-4in1", "demo-5in"
SESSION_FILE = "20260105T101500000000Z.json"
SESSION = {"version": 1, "name": "Bench session", "stage": 2, "checks": [[True, False, False]] * 8,
           "notes": ["gyro noise looks fine"] + [""] * 7,
           "tests": [{"id": "t1", "created": "2026-01-05T10:10:00Z", "stage": 1, "setting": "d_min roll", "before": "30",
                      "after": "34", "observation": "less bounce-back", "heat": "Warm", "outcome": "Keep",
                      "log": {"filename": "LOG00012.BBL", "logIndex": 0}}]}


def commits(vault_dir: Path) -> int:
    return int(git(vault_dir, "rev-list", "--count", "HEAD").stdout.strip())


def clean(vault_dir: Path) -> bool:
    return not git(vault_dir, "status", "--porcelain").stdout.strip()


def stored(vault_dir: Path, kind: str, owner: str) -> list[str]:
    d = vault_dir / "docs" / kind / owner
    return sorted(p.name for p in d.iterdir() if p.name != "docs.yaml") if d.is_dir() else []


def upload(client, url: str, name: str, data: bytes, **fields):
    return client.post(url, files={"file": (name, data)}, data=fields, follow_redirects=False)


# ---- reference docs on the part page ---------------------------------------------------------------

def test_part_page_docs_upload_list_filter_delete(client, vault_dir):
    page = client.get(f"/parts/{FC}")
    assert page.status_code == 200 and 'id="docs"' in page.text and "No docs for this part yet" in page.text
    assert f'action="/parts/{FC}/docs"' in page.text and 'enctype="multipart/form-data"' in page.text
    assert all(f'<option value="{t}">' in page.text for t in ("pinout", "wiring", "schematic", "manual", "datasheet"))

    before = commits(vault_dir)
    r = upload(client, f"/parts/{FC}/docs", "FC pin out.PNG", PNG, type="pinout", caption="GPS on T5/R5",
               source_url="https://example.test/fc", revision_note="drawn for rev B, not checked on rev C")
    assert r.status_code == 303, r.text
    assert r.headers["location"].startswith(f"/parts/{FC}?flash=") and r.headers["location"].endswith("#docs")
    assert commits(vault_dir) == before + 1 and clean(vault_dir)      # file + metadata in one commit
    (png_id,) = stored(vault_dir, "parts", FC)
    assert (vault_dir / "docs" / "parts" / FC / png_id).read_bytes() == PNG

    time.sleep(1.1)   # stored names carry a one-second timestamp
    assert upload(client, f"/parts/{FC}/docs", "manual.pdf", PDF, type="manual").status_code == 303
    pdf_id = next(n for n in stored(vault_dir, "parts", FC) if n.endswith(".pdf"))

    text = client.get(f"/parts/{FC}").text
    assert f'<img loading="lazy" decoding="async" src="/parts/{FC}/docs/{png_id}/file"' in text     # image thumbnail
    assert f'href="/parts/{FC}/docs/{pdf_id}/file" target="_blank" rel="noopener"' in text and ">PDF<" in text
    assert "GPS on T5/R5" in text and "drawn for rev B, not checked on rev C" in text
    assert 'href="https://example.test/fc" target="_blank" rel="noopener noreferrer"' in text
    assert "FC pin out.PNG" in text and "70 B" in text and f'action="/parts/{FC}/docs/{png_id}/delete"' in text
    # type filter: only shown with two or more types; counts cover everything, the list only the chosen type
    assert f'href="/parts/{FC}?doc_type=manual#docs"' in text and 'all <span class="n">2</span>' in text
    only = client.get(f"/parts/{FC}?doc_type=manual").text
    assert pdf_id in only and png_id not in only and 'all <span class="n">2</span>' in only
    assert "No schematic docs for this part" in client.get(f"/parts/{FC}?doc_type=schematic").text
    assert png_id in client.get(f"/parts/{FC}?doc_type=bogus").text      # unknown filter = no filter

    # the files themselves: fixed type, inline, never sniffed, sandboxed (PDF viewers do not run in a sandbox)
    for prefix in ("", "/classic"):
        f = client.get(f"{prefix}/parts/{FC}/docs/{png_id}/file")
        assert f.status_code == 200 and f.content == PNG and f.headers["content-type"] == "image/png"
        assert f.headers["x-content-type-options"] == "nosniff" and f.headers["content-disposition"].startswith("inline")
        assert "sandbox" in f.headers["content-security-policy"] and "default-src 'none'" in f.headers["content-security-policy"]
    f = client.get(f"/parts/{FC}/docs/{pdf_id}/file")
    assert f.content == PDF and f.headers["content-type"] == "application/pdf" and f.headers["x-content-type-options"] == "nosniff"

    # delete: one commit, the file is gone, the page no longer lists it
    before = commits(vault_dir)
    r = client.post(f"/parts/{FC}/docs/{png_id}/delete", data={"next": f"/parts/{FC}#docs"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"/parts/{FC}?flash=") and r.headers["location"].endswith("#docs")
    assert commits(vault_dir) == before + 1 and clean(vault_dir) and stored(vault_dir, "parts", FC) == [pdf_id]
    assert client.get(f"/parts/{FC}/docs/{png_id}/file").status_code == 404
    assert client.post(f"/parts/{FC}/docs/{png_id}/delete").status_code == 404
    assert png_id not in client.get(f"/parts/{FC}").text
    # a return address that is not this app is ignored
    r = client.post(f"/parts/{FC}/docs/{pdf_id}/delete", data={"next": "https://evil.example/x"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"/parts/{FC}?flash=")
    assert stored(vault_dir, "parts", FC) == [] and "No docs for this part yet" in client.get(f"/parts/{FC}").text


def test_doc_uploads_are_validated_like_the_api(client, vault_dir, monkeypatch):
    before = commits(vault_dir)
    bad = [("x.html", b"<script>alert(1)</script>"), ("x.HTM", b"<b>"), ("x.svg", b"<svg onload=alert(1)/>"),
           ("x.js", b"alert(1)"), ("x.exe", b"MZ"), ("noext", PNG), ("x.png.html", PNG), ("fake.pdf", b"plain text"),
           ("fake.png", b"<svg xmlns='x'/>"), ("bin.txt", b"\x00\xff\xfe"), ("empty.png", b"")]
    for name, data in bad:
        for url in (f"/parts/{FC}/docs", f"/classic/parts/{FC}/docs", f"/drone/{DRONE}/docs", f"/classic/drone/{DRONE}/docs"):
            assert upload(client, url, name, data).status_code == 400, (url, name)
        assert client.post(f"/api/parts/{FC}/docs", files={"file": (name, data)}).status_code == 400, name   # same answer
    for url in (f"/parts/{FC}/docs", f"/drone/{DRONE}/docs"):
        assert client.post(url, data={"type": "pinout"}).status_code == 400                         # no file
        assert upload(client, url, "a.png", PNG, type="selfie").status_code == 400                  # unknown type
        assert upload(client, url, "a.png", PNG, source_url="javascript:alert(1)").status_code == 400
    assert upload(client, "/parts/nope/docs", "a.png", PNG).status_code == 404
    assert upload(client, "/drone/nope/docs", "a.png", PNG).status_code == 404
    assert client.post("/parts/nope/docs/x.png/delete").status_code == 404
    monkeypatch.setattr(docs_routes, "DOC_MAX_BYTES", 32)                                           # 25 MB in production
    r = upload(client, f"/parts/{FC}/docs", "big.png", PNG)
    assert r.status_code == 400 and "larger than" in r.text
    assert not (vault_dir / "docs").exists() and commits(vault_dir) == before and clean(vault_dir)
    # hostile file names are reduced to a plain name inside the owner's own folder
    monkeypatch.setattr(docs_routes, "DOC_MAX_BYTES", 1024)
    assert upload(client, f"/parts/{FC}/docs", "../../../evil.png", PNG).status_code == 303
    (name,) = stored(vault_dir, "parts", FC)
    assert name.endswith("-evil.png") and not (vault_dir.parent / "evil.png").exists() and not (vault_dir / "evil.png").exists()


def test_upload_size_cap_is_25_mb():
    assert docs_routes.DOC_MAX_BYTES == 25 * 1024 * 1024


# ---- reference docs on the drone page ------------------------------------------------------------------

def test_drone_page_docs_grouped_by_part(client, vault, vault_dir):
    assert "Reference docs" not in client.get(f"/drone/{DRONE}").text            # nothing yet: no panel on the overview
    tab = client.get(f"/drone/{DRONE}?tab=docs")
    assert tab.status_code == 200 and f'action="/drone/{DRONE}/docs"' in tab.text and "Whole drone" in tab.text
    assert f'href="/parts/{FC}#docs"' in tab.text and f'href="/parts/{ESC}#docs"' in tab.text   # where part docs are added

    esc = vault.add_doc("parts", ESC, "esc.png", PNG, "pinout", caption="ESC pads")
    fc = vault.add_doc("parts", FC, "fc.pdf", PDF, "manual", caption="FC manual")
    other = vault.add_doc("parts", "d3-fc-f405", "other.png", PNG, "pinout", caption="3in board pads")
    r = upload(client, f"/drone/{DRONE}/docs", "plan.md", b"# wiring plan\n", type="wiring", caption="Build plan",
               next=f"/drone/{DRONE}?tab=docs")
    assert r.status_code == 303 and r.headers["location"].startswith(f"/drone/{DRONE}?tab=docs&flash=")
    (own,) = stored(vault_dir, "drones", DRONE)

    text = client.get(f"/drone/{DRONE}?tab=docs").text
    assert text.index("FC manual") < text.index("ESC pads") < text.index("Build plan")   # FC, then ESC, then the drone itself
    assert "3in board pads" not in text and other["id"] not in text
    assert f'src="/parts/{ESC}/docs/{esc["id"]}/file"' in text and f'href="/parts/{FC}/docs/{fc["id"]}/file"' in text
    assert f'href="/drone/{DRONE}/docs/{own}/file"' in text and ">TXT<" in text
    assert f'action="/parts/{FC}/docs/{fc["id"]}/delete"' in text and f'action="/drone/{DRONE}/docs/{own}/delete"' in text
    assert f'name="next" value="/drone/{DRONE}?tab=docs"' in text
    # type filter over the whole drone
    assert 'all <span class="n">3</span>' in text and f'href="/drone/{DRONE}?tab=docs&amp;doc_type=wiring"' in text
    only = client.get(f"/drone/{DRONE}?tab=docs&doc_type=manual").text
    assert "FC manual" in only and "ESC pads" not in only and "Build plan" not in only
    assert "No schematic docs" in client.get(f"/drone/{DRONE}?tab=docs&doc_type=schematic").text
    # read-only panel on the overview, with the same filter
    over = client.get(f"/drone/{DRONE}").text
    assert "Reference docs" in over and "ESC pads" in over and "Build plan" in over and "/delete" not in over
    assert "ESC pads" not in client.get(f"/drone/{DRONE}?doc_type=wiring").text

    f = client.get(f"/drone/{DRONE}/docs/{own}/file")
    assert f.status_code == 200 and f.content == b"# wiring plan\n" and f.headers["content-type"].startswith("text/plain")
    assert f.headers["x-content-type-options"] == "nosniff" and "sandbox" in f.headers["content-security-policy"]
    assert client.get(f"/classic/drone/{DRONE}/docs/{own}/file").status_code == 200
    # a doc is only reachable under its own owner
    assert client.get(f"/drone/{DRONE}/docs/{fc['id']}/file").status_code == 404
    assert client.get(f"/parts/{ESC}/docs/{fc['id']}/file").status_code == 404
    assert client.post(f"/parts/{ESC}/docs/{fc['id']}/delete").status_code == 404

    # deleting a part's doc from the drone tab comes back to the drone tab
    r = client.post(f"/parts/{FC}/docs/{fc['id']}/delete", data={"next": f"/drone/{DRONE}?tab=docs"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"/drone/{DRONE}?tab=docs&flash=")
    r = client.post(f"/drone/{DRONE}/docs/{own}/delete", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"/drone/{DRONE}?tab=docs&flash=")
    text = client.get(f"/drone/{DRONE}?tab=docs").text
    assert "FC manual" not in text and "Build plan" not in text and "ESC pads" in text and clean(vault_dir)


def test_docs_follow_the_part_and_survive_hand_edits(client, vault, vault_dir):
    d = vault.add_doc("parts", "d3-fc-f405", "f405.png", PNG, "pinout", caption="F405 pads")
    assert "F405 pads" not in client.get(f"/drone/{DRONE}?tab=docs").text
    vault.move_part("d3-fc-f405", DRONE)
    assert "F405 pads" in client.get(f"/drone/{DRONE}?tab=docs").text
    # metadata edited by hand (odd size, a link that is not http, a file entry that points away) still renders safely
    meta = vault_dir / "docs" / "parts" / "d3-fc-f405" / "docs.yaml"
    meta.write_text(f"- id: {d['id']}\n  file: ../../../parts.yaml\n  type: pinout\n  name: f405.png\n"
                    "  caption: F405 pads\n  size: big\n  source_url: 'javascript:alert(1)'\n")
    page = client.get("/parts/d3-fc-f405")
    assert page.status_code == 200 and "F405 pads" in page.text and "javascript:" not in page.text
    assert client.get(f"/parts/d3-fc-f405/docs/{d['id']}/file").status_code == 404
    # metadata that is no longer YAML, or no longer a list of entries, is reported on the page instead of breaking it
    for broken in ("- {id: broken\n", "just: a mapping\n", "- a bare string\n"):
        meta.write_text(broken)
        for path in ("/parts/d3-fc-f405", f"/drone/{DRONE}", f"/drone/{DRONE}?tab=docs"):
            page = client.get(path)
            assert page.status_code == 200 and "reference docs could not be read" in page.text, (broken, path)
        assert client.get(f"/drone/{DRONE}?tab=parts").status_code == 200
        # ... and uploads, files and deletes for that part answer 400 rather than failing
        r = upload(client, "/parts/d3-fc-f405/docs", "x.png", PNG)
        assert r.status_code == 400 and "cannot be read" in r.text, broken
        assert client.get(f"/parts/d3-fc-f405/docs/{d['id']}/file").status_code == 400
        assert client.post(f"/parts/d3-fc-f405/docs/{d['id']}/delete").status_code == 400
    assert stored(vault_dir, "parts", "d3-fc-f405") == [d["id"]]


# ---- cross-site, token ------------------------------------------------------------------------------------

def test_cross_origin_doc_writes_are_refused(client, vault, vault_dir):
    d = vault.add_doc("parts", FC, "keep.png", PNG, "pinout")
    own = vault.add_doc("drones", DRONE, "keep.txt", b"keep\n")
    before = commits(vault_dir)
    for headers in ({"Origin": EVIL}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}, {"Referer": EVIL + "/page"},
                    {"Origin": "http://testserver:9999"}):
        for prefix in ("", "/classic"):
            for url in (f"{prefix}/parts/{FC}/docs", f"{prefix}/drone/{DRONE}/docs"):
                r = client.post(url, files={"file": ("x.png", PNG)}, data={"type": "pinout"}, headers=headers, follow_redirects=False)
                assert r.status_code == 403 and "cross-site" in r.text, (url, headers)
            for url in (f"{prefix}/parts/{FC}/docs/{d['id']}/delete", f"{prefix}/drone/{DRONE}/docs/{own['id']}/delete"):
                assert client.post(url, headers=headers, follow_redirects=False).status_code == 403, (url, headers)
    assert commits(vault_dir) == before and stored(vault_dir, "parts", FC) == [d["id"]] and stored(vault_dir, "drones", DRONE) == [own["id"]]
    # the same requests from the app's own pages work
    same = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    time.sleep(1.1)
    assert client.post(f"/parts/{FC}/docs", files={"file": ("y.png", PNG)}, headers=same, follow_redirects=False).status_code == 303
    assert client.post(f"/drone/{DRONE}/docs/{own['id']}/delete", headers=same, follow_redirects=False).status_code == 303
    assert client.get(f"/parts/{FC}/docs/{d['id']}/file", headers={"Origin": EVIL}).status_code == 200   # reads are not writes


def test_docs_need_the_token_when_one_is_set(token_client, vault_dir):
    d = Vault(vault_dir).add_doc("parts", FC, "pin.png", PNG, "pinout")
    for path in (f"/parts/{FC}/docs/{d['id']}/file", f"/drone/{DRONE}?tab=docs", f"/drone/{DRONE}/tunes/{SESSION_FILE}", "/drones"):
        r = token_client.get(path)
        assert r.status_code == 303 and r.headers["location"].startswith("/login?next="), path
    assert token_client.post(f"/parts/{FC}/docs", files={"file": ("x.png", PNG)}).status_code == 303
    assert token_client.post(f"/parts/{FC}/docs/{d['id']}/delete").status_code == 303
    assert stored(vault_dir, "parts", FC) == [d["id"]]
    assert token_client.get(f"/parts/{FC}/docs/{d['id']}/file", headers={"Authorization": "Bearer s3cret"}).content == PNG


# ---- the same routes through a real uvicorn on loopback ---------------------------------------------------

@pytest.fixture(scope="module")
def live(tmp_path_factory):
    """`python -m app` on 127.0.0.1 with docs on a part and a drone, a saved session, and secrets to aim at."""
    tmp = tmp_path_factory.mktemp("live-ui")
    vault = make_vault(tmp)
    (vault / "secret.txt").write_text("VAULT-ROOT-SECRET\n")
    (tmp / "outside.txt").write_text("OUTSIDE-VAULT-SECRET\n")
    (vault / "tunes" / DRONE).mkdir(parents=True)
    (vault / "tunes" / DRONE / SESSION_FILE).write_text(json.dumps(SESSION))
    (vault / "tunes" / DRONE / "secret.json").write_text('{"name": "VAULT-ROOT-SECRET"}')
    git(vault, "add", "-A")
    git(vault, "commit", "-q", "-m", "secrets to aim at")
    srv = start_live(vault, tmp)
    try:
        body, ctype = multipart({"type": "pinout", "caption": "probe"}, {"file": ("probe.png", PNG)})
        status, _, out = raw(srv.port, "POST", f"/parts/{FC}/docs", {"Content-Type": ctype, "Origin": srv.origin}, body)
        assert status == 303, (status, out[:300])
        body, ctype = multipart({"type": "wiring"}, {"file": ("probe.txt", b"DRONE-DOC\n")})
        status, _, out = raw(srv.port, "POST", f"/drone/{DRONE}/docs", {"Content-Type": ctype, "Origin": srv.origin}, body)
        assert status == 303, (status, out[:300])
        (srv.part_doc,) = stored(vault, "parts", FC)
        (srv.drone_doc,) = stored(vault, "drones", DRONE)
        yield srv
    finally:
        stop_live(srv)


TRAVERSAL = [
    f"/parts/{FC}/docs/..%2Fdocs.yaml/file",
    f"/parts/{FC}/docs/docs.yaml/file",
    f"/parts/{FC}/docs/..%2F..%2F..%2Fparts.yaml/file",
    f"/parts/{FC}/docs/%2e%2e%2f%2e%2e%2f%2e%2e%2ffleet.json/file",
    f"/parts/{FC}/docs/%2E%2E%2F%2E%2E%2F%2E%2E%2Fsecret.txt/file",
    f"/parts/{FC}/docs/../../../fleet.json/file",
    f"/parts/{FC}/docs/../../../secret.txt",
    f"/parts/{FC}/docs/..%2F..%2F..%2F..%2Foutside.txt/file",
    f"/parts/{FC}/docs/.git/file",
    f"/classic/parts/{FC}/docs/..%2Fdocs.yaml/file",
    f"/classic/parts/{FC}/docs/..%2F..%2F..%2Fsecret.txt/file",
    "/parts/../docs/x.png/file",
    "/parts/%2E%2E/docs/x.png/file",
    "/parts/..%2F..%2Ffleet.json/docs/x.png/file",
    "/parts/.git/docs/config/file",
    "/classic/parts/%2E%2E/docs/x.png/file",
    f"/drone/{DRONE}/docs/..%2Fdocs.yaml/file",
    f"/drone/{DRONE}/docs/docs.yaml/file",
    f"/drone/{DRONE}/docs/..%2F..%2F..%2Fsecret.txt/file",
    f"/drone/{DRONE}/docs/%2e%2e%2f%2e%2e%2f%2e%2e%2ffleet.json/file",
    f"/drone/{DRONE}/docs/../../../secret.txt/file",
    f"/drone/{DRONE}/docs/..%2F..%2F..%2F..%2Foutside.txt/file",
    f"/classic/drone/{DRONE}/docs/..%2F..%2F..%2Ffleet.json/file",
    "/drone/../docs/x.png/file",
    "/drone/%2E%2E/docs/x.png/file",
    "/drone/..%2Fparts/docs/x.png/file",
    f"/drone/{DRONE}/tunes/..%2F..%2Fsecret.txt",
    f"/drone/{DRONE}/tunes/%2E%2E%2F%2E%2E%2Ffleet.json",
    f"/drone/{DRONE}/tunes/../../secret.txt",
    f"/drone/{DRONE}/tunes/secret.json",
    f"/drone/{DRONE}/tunes/..%2F..%2Fdocs%2Fparts%2F{FC}%2Fdocs.yaml",
    f"/classic/drone/{DRONE}/tunes/..%2F..%2Ffleet.json",
    f"/classic/drone/{DRONE}/tunes/secret.json",
    f"/drone/../tunes/{SESSION_FILE}",
    f"/drone/%2E%2E/tunes/{SESSION_FILE}",
    f"/drone/..%2F{DRONE}/tunes/{SESSION_FILE}",
]


@pytest.mark.parametrize("path", TRAVERSAL)
def test_traversal_is_refused_by_the_running_server(live, path):
    status, _, body = raw(live.port, "GET", path)
    assert status in (400, 404), (path, status, body[:200])
    assert not any(s in body for s in SECRETS), (path, body[:300])


def test_traversal_fixture_is_meaningful(live):
    """The same server does serve the legitimate files and pages, so the 404s above are not vacuous."""
    for prefix in ("", "/classic"):
        status, headers, body = raw(live.port, "GET", f"{prefix}/parts/{FC}/docs/{live.part_doc}/file")
        assert status == 200 and body == PNG and headers["content-type"] == "image/png" and headers["x-content-type-options"] == "nosniff"
        status, headers, body = raw(live.port, "GET", f"{prefix}/drone/{DRONE}/docs/{live.drone_doc}/file")
        assert status == 200 and body == b"DRONE-DOC\n" and headers["content-type"].startswith("text/plain")
        status, _, body = raw(live.port, "GET", f"{prefix}/drone/{DRONE}/tunes/{SESSION_FILE}")
        assert status == 200 and b"Bench session" in body and b"d_min roll" in body
    status, _, body = raw(live.port, "GET", f"/parts/{FC}")
    assert status == 200 and live.part_doc.encode() in body and b">probe<" in body
    status, _, body = raw(live.port, "GET", f"/drone/{DRONE}?tab=docs")
    assert status == 200 and live.part_doc.encode() in body and live.drone_doc.encode() in body
    assert (live.vault / "secret.txt").is_file() and (live.vault.parent / "outside.txt").is_file()
    assert (live.vault / "tunes" / DRONE / "secret.json").is_file()


def test_doc_links_out_of_the_folder_are_not_followed(live):
    folder = live.vault / "docs" / "parts" / FC
    (folder / "link.png").symlink_to(live.vault / "secret.txt")
    try:
        assert raw(live.port, "GET", f"/parts/{FC}/docs/link.png/file")[0] == 404        # not in docs.yaml
        tune_link = live.vault / "tunes" / DRONE / "20260106T101500000000Z.json"
        tune_link.symlink_to(live.vault / "secret.txt")
        status, _, body = raw(live.port, "GET", f"/drone/{DRONE}/tunes/{tune_link.name}")
        assert status == 404 and b"VAULT-ROOT-SECRET" not in body
        status, _, body = raw(live.port, "GET", f"/drone/{DRONE}?tab=tunes")
        assert status == 200 and tune_link.name.encode() not in body and SESSION_FILE.encode() in body
        tune_link.unlink()
    finally:
        (folder / "link.png").unlink()


def test_live_traversal_and_cross_origin_posts(live):
    form = {"Origin": live.origin, "Content-Type": "application/x-www-form-urlencoded"}
    body, ctype = multipart({"type": "pinout"}, {"file": ("x.png", PNG)})
    up = {"Origin": live.origin, "Content-Type": ctype}
    for path in ("/parts/../docs", "/parts/%2E%2E/docs", "/parts/..%2F..%2Fx/docs", "/drone/../docs", "/drone/%2E%2E/docs",
                 "/drone/..%2Fparts/docs", "/classic/parts/%2E%2E/docs", "/parts/.git/docs"):
        status, _, out = raw(live.port, "POST", path, up, body)
        assert status in (400, 404), (path, status)
        assert not any(s in out for s in SECRETS), path
    for path in (f"/parts/{FC}/docs/..%2Fdocs.yaml/delete", f"/parts/{FC}/docs/docs.yaml/delete",
                 f"/parts/{FC}/docs/..%2F..%2F..%2Fparts.yaml/delete", f"/parts/{FC}/docs/..%2F..%2F..%2Fsecret.txt/delete",
                 f"/drone/{DRONE}/docs/..%2F..%2F..%2Ffleet.json/delete", f"/drone/{DRONE}/docs/..%2F..%2F..%2F..%2Foutside.txt/delete",
                 f"/parts/%2E%2E/docs/{live.part_doc}/delete", f"/classic/drone/{DRONE}/docs/docs.yaml/delete"):
        status, _, out = raw(live.port, "POST", path, form, b"")
        assert status in (400, 404), (path, status)
    for keep in ("secret.txt", "fleet.json", "parts.yaml", f"docs/parts/{FC}/docs.yaml", f"docs/drones/{DRONE}/docs.yaml"):
        assert (live.vault / keep).is_file(), keep
    assert (live.vault.parent / "outside.txt").is_file()
    assert stored(live.vault, "parts", FC) == [live.part_doc] and stored(live.vault, "drones", DRONE) == [live.drone_doc]
    assert not list(live.vault.parent.glob("*.png")) and not (live.vault.parent / "docs").exists()

    # another site cannot upload or delete through the visitor's browser
    for path in (f"/parts/{FC}/docs", f"/classic/parts/{FC}/docs", f"/drone/{DRONE}/docs"):
        status, _, out = raw(live.port, "POST", path, {"Content-Type": ctype, "Origin": EVIL}, body)
        assert status == 403 and b"cross-site" in out, path
    for path in (f"/parts/{FC}/docs/{live.part_doc}/delete", f"/drone/{DRONE}/docs/{live.drone_doc}/delete"):
        status, _, out = raw(live.port, "POST", path, {**form, "Origin": EVIL}, b"")
        assert status == 403 and b"cross-site" in out, path
    assert stored(live.vault, "parts", FC) == [live.part_doc] and stored(live.vault, "drones", DRONE) == [live.drone_doc]
    # an .html upload from the app's own origin is still refused
    body, ctype = multipart({"type": "manual"}, {"file": ("x.html", b"<script>alert(1)</script>")})
    assert raw(live.port, "POST", f"/parts/{FC}/docs", {"Content-Type": ctype, "Origin": live.origin}, body)[0] == 400
    assert stored(live.vault, "parts", FC) == [live.part_doc]


# ---- saved tuning sessions (read-only) and the link out to blackbox analysis ---------------------------------

def test_saved_sessions_are_listed_read_only(client, vault, vault_dir):
    tab = client.get(f"/drone/{DRONE}?tab=tunes")
    assert tab.status_code == 200 and "No saved sessions for this drone" in tab.text
    assert "saved tuning session" not in client.get(f"/drone/{DRONE}").text
    saved = client.post(f"/api/drones/{DRONE}/tunes", json=SESSION)      # the API that writes them is unchanged
    assert saved.status_code == 200, saved.text
    name = saved.json()["file"]
    assert client.get(f"/api/drones/{DRONE}/tunes").json() == [name]

    tab = client.get(f"/drone/{DRONE}?tab=tunes").text
    assert f'href="/drone/{DRONE}/tunes/{name}"' in tab and "Bench session" in tab and name in tab
    assert "1 saved tuning session" in client.get(f"/drone/{DRONE}").text
    for prefix in ("", "/classic"):
        page = client.get(f"{prefix}/drone/{DRONE}/tunes/{name}")
        assert page.status_code == 200 and "Bench session" in page.text and "read-only" in page.text
        assert "d_min roll" in page.text and "less bounce-back" in page.text and "LOG00012.BBL #0" in page.text
        assert "gyro noise looks fine" in page.text and f'href="/api/drones/{DRONE}/tunes/{name}"' in page.text
    assert "<form" not in re.sub(r'<form class="search".*?</form>|<form method="post" action="/logout".*?</form>', "", page.text, flags=re.S)

    # only names of the saved-session form, only real files in the drone's own folder
    folder = vault_dir / "tunes" / DRONE
    (folder / "notes.json").write_text("{}")
    (folder / "20260107T101500000000Z.json").write_text("not json")
    (folder / "20260108T101500000000Z.json").write_text("[1, 2]")
    for bad in ("notes.json", "nope.json", "20260109T101500000000Z.json", "..%2F..%2Ffleet.json", "20260107T101500000000Z.txt"):
        assert client.get(f"/drone/{DRONE}/tunes/{bad}").status_code == 404, bad
    assert client.get(f"/drone/{DRONE}/tunes/20260107T101500000000Z.json").status_code == 400
    assert client.get(f"/drone/{DRONE}/tunes/20260108T101500000000Z.json").status_code == 400
    assert client.get(f"/drone/nope/tunes/{name}").status_code == 404
    tab = client.get(f"/drone/{DRONE}?tab=tunes")
    assert tab.status_code == 200 and "notes.json" not in tab.text and "20260107T101500000000Z.json" in tab.text
    with pytest.raises(NotFound):
        tunes.load_session(vault, DRONE, "../../fleet.json")
    with pytest.raises(NotFound):
        tunes.saved_sessions(vault, "..")
    assert tunes.saved_sessions(vault, "demo-whoop") == []


def test_blackbox_analysis_links_to_the_hosted_pidtuna(client):
    assert web.BLACKBOX_URL == "https://manwe-777.github.io/pid-tuna/"
    link = re.compile(r'<a[^>]*href="https://manwe-777\.github\.io/pid-tuna/"[^>]*>')
    for path in ("/", "/drones", "/parts", f"/parts/{FC}", f"/drone/{DRONE}", f"/drone/{DRONE}?tab=tunes", "/setup", "/classic/"):
        text = client.get(path).text
        tags = link.findall(text)
        assert tags, path
        assert all('target="_blank"' in t and 'rel="noopener"' in t for t in tags), (path, tags)
        assert "PIDtuna by Manwe-777" in text and "not uploaded" in text, path
    nav = re.search(r'<nav class="main">.*?</nav>', client.get("/").text, re.S).group(0)
    assert "Blackbox analysis" in nav and link.search(nav)
    head = client.get(f"/drone/{DRONE}?tab=issues").text.split('<nav class="tabs">')[0].split("</header>")[1]
    assert "Blackbox analysis" in head and link.search(head)                      # on the drone page itself, every tab
    tab = client.get(f"/drone/{DRONE}?tab=tunes").text
    assert "runs in your browser" in tab and "is not uploaded" in tab
    # the app links out; it does not load anything from there
    for path in ("/", f"/drone/{DRONE}?tab=tunes"):
        text = client.get(path).text
        assert not re.search(r'<(script|img|link|iframe)[^>]*(src|href)="https?://', text), path
        assert "form-action 'self'" in client.get(path).headers["content-security-policy"]


def test_flight_page_points_at_the_analyser_when_a_log_is_attached(client):
    form = {"drone": DRONE, "minutes": "3", "outcome": "ok"}
    r = client.post("/flights", data=form, files={"blackbox": ("LOG00001.BBL", b"BBL")}, follow_redirects=False)
    with_log = client.get(r.headers["location"].split("?")[0]).text
    assert "<h2>Blackbox analysis</h2>" in with_log and "LOG00001.BBL" in with_log
    time.sleep(1.1)
    r = client.post("/flights", data=form, files={"edgetx_log": ("tx.csv", b"t\n0\n")}, follow_redirects=False)
    assert "<h2>Blackbox analysis</h2>" not in client.get(r.headers["location"].split("?")[0]).text


# ---- smaller pages and forms ---------------------------------------------------------------------------------

def test_drones_page_and_navigation(client):
    r = client.get("/drones")
    assert r.status_code == 200 and "<h1 class=\"grow\">Drones</h1>" in r.text
    for key in ("demo-3in", "demo-5in", "demo-10in", "demo-whoop"):
        assert f'href="/drone/{key}"' in r.text
    assert "GROUNDED" in r.text and "On order" not in r.text                 # the cards, without the rest of the dashboard
    assert 'href="/repairs/R-0001" title="Demo FC resets under hard throttle"' in r.text    # ticket title on the badge
    assert client.get("/classic/drones").status_code == 200
    nav = re.search(r'<nav class="main">.*?</nav>', client.get(f"/drone/{DRONE}").text, re.S).group(0)
    assert '<a href="/drones" class="on">Drones</a>' in nav
    dash = client.get("/").text
    assert "Kestrel" in dash and "On order" in dash and "Battery care" in dash   # the dashboard still has everything


def test_theme_switch_is_on_every_page(client):
    text = client.get("/").text
    assert 'id="theme"' in text and 'localStorage.getItem("fleet-theme")' in text and 'content="dark light"' in text
    css = client.get("/static/style.css").text
    assert ":root[data-theme=light]{" in css and "[data-theme=light] .badge.ok{" in css
    assert 'id="theme"' in client.get("/classic/parts").text


def test_battery_page_reaches_every_status_and_event(client, vault):
    page = client.get("/batteries/6S-1300-A").text
    for value in ("active", "storage", "retired", "damaged", "charged", "flown", "discharged"):
        assert f'<option value="{value}"' in page, value
    assert client.post("/batteries/6S-1300-A/status", data={"status": "damaged"}, follow_redirects=False).status_code == 303
    assert client.post("/batteries/6S-1300-A/event", data={"event": "discharged"}, follow_redirects=False).status_code == 303
    b = vault.battery("6S-1300-A")
    assert b["status"] == "damaged" and b["events"][-1]["event"] == "discharged"
    assert client.post("/batteries/6S-1300-A/status", data={"status": "lost"}).status_code == 400
    assert client.post("/batteries/6S-1300-A/event", data={"event": "exploded"}).status_code == 400
    # the add-pack form can be reached from a drone with that drone filled in
    assert f'href="/batteries?drone={DRONE}#add"' in client.get(f"/drone/{DRONE}?tab=batteries").text
    assert f'name="drones" value="{DRONE}"' in client.get(f"/batteries?drone={DRONE}").text


def test_list_pages_filter_by_text(client, vault):
    assert 'href="/repairs/R-0001"' in client.get("/repairs?q=hard+THROTTLE").text      # title
    assert 'href="/repairs/R-0001"' in client.get("/repairs?q=regulator+browns").text   # body
    r = client.get("/repairs?q=zzz-no-such-text")
    assert r.status_code == 200 and "No repair tickets match" in r.text and 'name="q" value="zzz-no-such-text"' in r.text
    assert "6S-1300-A" in client.get("/batteries?q=1300").text
    r = client.get("/batteries?q=zzz-no-such-text")
    assert r.status_code == 200 and "No packs match" in r.text
    vault.add_flight(DRONE, None, 120, "home-field", "ok", "smooth pack through the trees")
    assert "smooth pack" in client.get("/flights?q=TREES").text
    r = client.get("/flights?q=zzz-no-such-text")
    assert r.status_code == 200 and "No flights logged" in r.text
    assert client.get("/flights?q=%3Cscript%3E").text.count("<script>alert") == 0


def test_repair_page_shows_and_takes_photos(client, vault_dir):
    page = client.get("/repairs/R-0001").text
    assert "No photos on this ticket" in page and f'action="/drone/{DRONE}/photos"' in page
    assert 'name="repair" value="R-0001"' in page and 'name="next" value="/repairs/R-0001"' in page
    r = client.post(f"/drone/{DRONE}/photos", files={"photo": ("bench.jpg", JPEG, "image/jpeg")},
                    data={"repair": "R-0001", "caption": "burnt regulator", "next": "/repairs/R-0001"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/repairs/R-0001?flash=")
    (name,) = [p.name for p in (vault_dir / "photos" / DRONE).iterdir()]
    page = client.get("/repairs/R-0001").text
    assert f'<img loading="lazy" src="/photos/{DRONE}/{name}" alt="burnt regulator"' in page and "No photos on this ticket" not in page
    assert client.get(f"/photos/{DRONE}/{name}").content == JPEG
    # the caption is shown with the photo on the drone's Files tab, and closed tickets can be chosen there too
    files = client.get(f"/drone/{DRONE}?tab=files").text
    assert "burnt regulator" in files and '<option value="R-0001">' in files
    # a return address that is not this app is ignored; a refused type is refused before any redirect
    time.sleep(1.1)
    r = client.post(f"/drone/{DRONE}/photos", files={"photo": ("b.jpg", JPEG, "image/jpeg")},
                    data={"next": "//evil.example/x"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"/drone/{DRONE}?tab=files")
    assert client.post(f"/drone/{DRONE}/photos", files={"photo": ("x.html", b"<b>", "image/jpeg")},
                       data={"next": "/repairs/R-0001"}).status_code == 400
    # a broken captions file does not break the page
    (vault_dir / "photo-captions" / f"{DRONE}.json").write_text("{not json")
    assert client.get(f"/drone/{DRONE}?tab=files").status_code == 200


def test_config_tab_lists_every_value_and_remap_covers_all_groups(client):
    text = client.get(f"/drone/{DRONE}?tab=config").text
    assert "PIDs, filters and rates" in text and "<h3>Master</h3>" in text and "failsafe_procedure" in text
    form = client.get(f"/drone/{DRONE}/remap").text
    for group in ("rx", "msp", "gps", "esc", "vtx", "blackbox", "telemetry"):
        assert f'<select name="{group}">' in form, group
    r = client.post(f"/drone/{DRONE}/remap", data={"snap": "2026-01-10_183000.txt", "target_board": "NEWB", "uarts": "UART1,UART2,UART3",
                                                    "rx": "UART2", "blackbox": "UART3", "telemetry": "UART1"})
    assert r.status_code == 200 and "serial UART2 64" in r.text and '<option selected>UART3</option>' in r.text


def test_part_page_shows_order_number_and_qr_labels_link(client, vault):
    pid = vault.add_part({"name": "Spare VTX", "category": "vtx", "status": "in_stock"})
    vault.update_part(pid, {"order": "A-1234", "bought": "2026-01-02"})
    text = client.get(f"/parts/{pid}").text
    assert "A-1234" in text and "<dt>Bought</dt><dd>2026-01-02</dd>" in text
    qr = client.get("/qr").text
    assert f'<a href="/parts/{pid}">Spare VTX</a>' in qr and f'<a href="/drone/{DRONE}">' in qr and '<a href="/batteries/6S-1300-A">' in qr


def test_add_site_form_takes_the_last_flown_date(client, vault):
    assert 'name="last_flown" type="date"' in client.get("/sites").text.split("<h2>Add site</h2>")[1]
    r = client.post("/sites", data={"name": "River bend", "last_flown": "2026-01-03"}, follow_redirects=False)
    assert r.status_code == 303 and str(vault.site("river-bend")["last_flown"]) == "2026-01-03"


def test_redirect_keeps_the_anchor_after_the_flash():
    assert web.redirect("/parts/x#docs", "added a b").headers["location"] == "/parts/x?flash=added%20a%20b#docs"
    assert web.redirect("/drone/x?tab=docs#top", "ok").headers["location"] == "/drone/x?tab=docs&flash=ok#top"
    assert web.redirect("/parts/x", "ok").headers["location"] == "/parts/x?flash=ok"
    assert web.redirect("/parts/x#docs").headers["location"] == "/parts/x#docs"
    assert [web._filesize(n) for n in (70, 2048, 3 * 1024 * 1024, "big", None)] == ["70 B", "2 kB", "3.0 MB", "", ""]


# ---- with the optional single-page UI mounted, the built-in pages keep working under /classic/ ----------------

def test_builtin_pages_work_next_to_an_optional_spa(settings, tmp_path, vault_dir, monkeypatch):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("shell")
    monkeypatch.setenv("FLEET_UI_DIR", str(ui))
    with TestClient(create_app(settings), follow_redirects=False) as c:
        assert c.get("/").text == "shell"
        assert "Fleet" in c.get("/classic/").text and c.get("/classic/drones").status_code == 200
        r = c.post(f"/classic/parts/{FC}/docs", files={"file": ("pin.png", PNG)}, data={"type": "pinout"})
        assert r.status_code == 303
        (name,) = stored(vault_dir, "parts", FC)
        assert c.get(f"/classic/parts/{FC}/docs/{name}/file").content == PNG
        assert name in c.get(f"/classic/drone/{DRONE}?tab=docs").text
        assert c.get(f"/classic/drone/{DRONE}?tab=tunes").status_code == 200
        assert c.post(f"/classic/parts/{FC}/docs/{name}/delete").status_code == 303 and stored(vault_dir, "parts", FC) == []
