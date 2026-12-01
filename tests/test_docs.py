"""Reference docs (pinouts, wiring diagrams, manuals) on parts and drones: vault layer + /api routes."""
from __future__ import annotations

import base64
import subprocess

import pytest

from app import vault as vaultmod
from app.vault import BadInput, NotFound, Vault

# 1x1 transparent PNG
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
FC, ESC, DRONE = "d5-fc-f722", "d5-esc-4in1", "demo-5in"


def changed(vault_dir) -> list[str]:
    out = subprocess.check_output(["git", "-C", str(vault_dir), "diff", "--name-status", "HEAD^", "HEAD"], text=True)
    return sorted(out.splitlines())


def clean(vault_dir) -> bool:
    return not subprocess.check_output(["git", "-C", str(vault_dir), "status", "--porcelain"], text=True).strip()


# ---- vault layer --------------------------------------------------------------------------------

def test_add_list_filter_delete(vault: Vault, vault_dir):
    assert vault.docs("parts", FC) == []
    d = vault.add_doc("parts", FC, "FC pin out.PNG", PNG, "pinout", caption="GPS on T5/R5",
                      source_url="https://example.test/fc", revision_note="black board diagram, NOT verified on green")
    assert d["id"].endswith("-FC_pin_out.png") and d["path"] == f"docs/parts/{FC}/{d['id']}"
    assert d["is_image"] and d["media"] == "image/png" and d["size"] == len(PNG) and d["name"] == "FC pin out.PNG"
    assert d["revision_note"].startswith("black board") and d["source_url"] == "https://example.test/fc"
    assert (vault_dir / d["path"]).read_bytes() == PNG
    # file + metadata land in ONE commit, nothing left dirty
    assert changed(vault_dir) == sorted([f"A\t{d['path']}", f"A\tdocs/parts/{FC}/docs.yaml"]) and clean(vault_dir)

    m = vault.add_doc("parts", FC, "manual.pdf", PDF, "manual")
    assert not m["is_image"] and m["media"] == "application/pdf" and "caption" not in m
    t = vault.add_doc("drones", DRONE, "factory-diff.txt", b"set foo = 1\n")
    assert t["type"] == "other" and t["media"].startswith("text/plain")
    assert [x["id"] for x in vault.docs("parts", FC)] == [d["id"], m["id"]]
    assert [x["id"] for x in vault.docs("parts", FC, "manual")] == [m["id"]]
    assert vault.docs("parts", FC, "schematic") == [] and vault.docs("parts", ESC) == []
    assert vault.doc_file("parts", FC, m["id"]).read_bytes() == PDF

    vault.delete_doc("parts", FC, d["id"])
    assert changed(vault_dir) == sorted([f"D\t{d['path']}", f"M\tdocs/parts/{FC}/docs.yaml"]) and clean(vault_dir)
    assert [x["id"] for x in vault.docs("parts", FC)] == [m["id"]] and not (vault_dir / d["path"]).exists()
    with pytest.raises(NotFound):
        vault.delete_doc("parts", FC, d["id"])
    vault.delete_doc("parts", FC, m["id"])
    assert vault.docs("parts", FC) == [] and clean(vault_dir)


def test_drone_docs_grouped_by_part(vault: Vault):
    vault.add_doc("parts", ESC, "esc.png", PNG, "pinout")
    vault.add_doc("parts", FC, "fc.png", PNG, "pinout")
    vault.add_doc("parts", FC, "fc.pdf", PDF, "manual")
    vault.add_doc("parts", "d3-fc-f405", "other-drone.png", PNG, "pinout")
    vault.add_doc("drones", DRONE, "build.md", b"# wiring notes\n", "wiring")
    g = vault.drone_docs(DRONE)
    assert [p["id"] for p in g["parts"]] == [FC, ESC]  # FC first, then ESC; other drones' parts excluded
    assert [len(p["docs"]) for p in g["parts"]] == [2, 1] and g["parts"][0]["category"] == "fc"
    assert [d["type"] for d in g["drone"]] == ["wiring"]
    only = vault.drone_docs(DRONE, "manual")
    assert [p["id"] for p in only["parts"]] == [FC] and only["drone"] == []


def test_rejects_bad_input(vault: Vault, vault_dir, monkeypatch):
    for name, data in [("x.svg", b"<svg/>"), ("x.html", b"<html>"), ("x.exe", b"MZ"), ("noext", b"abc"),
                       ("fake.pdf", b"not a pdf"), ("fake.png", b"<svg xmlns='x'/>"), ("bin.txt", b"\x00\xff\xfe"),
                       ("empty.png", b"")]:
        with pytest.raises(BadInput):
            vault.add_doc("parts", FC, name, data)
    with pytest.raises(BadInput):
        vault.add_doc("parts", FC, "a.png", PNG, "selfie")
    with pytest.raises(BadInput):
        vault.add_doc("parts", FC, "a.png", PNG, source_url="javascript:alert(1)")
    with pytest.raises(BadInput):
        vault.docs("parts", FC, "selfie")
    monkeypatch.setattr(vaultmod, "DOC_MAX_BYTES", 16)
    with pytest.raises(BadInput, match="larger than"):
        vault.add_doc("parts", FC, "big.png", PNG)
    assert not (vault_dir / "docs").exists() and clean(vault_dir)


def test_traversal_is_blocked(vault: Vault, vault_dir):
    # hostile upload names are reduced to a safe basename inside the part's own folder
    for hostile in ("../../../evil.png", "/etc/passwd.png", "..\\..\\evil.png", ".hidden.png"):
        d = vault.add_doc("parts", FC, hostile, PNG)
        p = (vault_dir / d["path"]).resolve()
        assert p.parent == (vault_dir / "docs" / "parts" / FC).resolve() and "/" not in d["id"] and ".." not in d["id"]
        vault.delete_doc("parts", FC, d["id"])
    for owner in ("..", "../parts", "../../etc", "d5-frame/..", ".git", "", "nope"):
        with pytest.raises(NotFound):
            vault.add_doc("parts", owner, "a.png", PNG)
        with pytest.raises(NotFound):
            vault.docs("drones", owner)
    with pytest.raises(NotFound):
        vault.docs("repairs", "R-0001")
    d = vault.add_doc("parts", FC, "a.png", PNG)
    for doc_id in ("../docs.yaml", "docs.yaml", "../../../parts.yaml", "nope.png"):
        with pytest.raises(NotFound):
            vault.doc_file("parts", FC, doc_id)
        with pytest.raises(NotFound):
            vault.delete_doc("parts", FC, doc_id)
    # metadata edited by hand to point outside the folder is not served
    meta = vault_dir / "docs" / "parts" / FC / "docs.yaml"
    meta.write_text(meta.read_text().replace(f"file: {d['id']}", "file: ../../../parts.yaml"))
    with pytest.raises(NotFound):
        vault.doc_file("parts", FC, d["id"])
    assert not (vault_dir.parent / "evil.png").exists() and (vault_dir / "parts.yaml").is_file()


def test_dirty_metadata_is_guarded(vault: Vault, vault_dir):
    vault.add_doc("parts", FC, "a.png", PNG)
    meta = vault_dir / "docs" / "parts" / FC / "docs.yaml"
    meta.write_text(meta.read_text() + "# hand edit\n")
    with pytest.raises(vaultmod.DirtyFile):
        vault.add_doc("parts", FC, "b.png", PNG)
    assert len(list(meta.parent.glob("*.png"))) == 1


# ---- /api routes --------------------------------------------------------------------------------

def test_api_pdf_upload_get_delete(client, vault_dir):
    base = f"/api/parts/{ESC}/docs"
    assert client.get(base).json() == []
    r = client.post(base, files={"file": ("AM32 manual.pdf", PDF, "application/pdf")},
                    data={"type": "manual", "caption": "vendor manual", "source_url": "https://example.test/m.pdf",
                          "revision_note": "layout match only"})
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["ok"] and doc["type"] == "manual" and doc["url"] == f"{base}/{doc['id']}/file"
    assert doc["path"].startswith(f"docs/parts/{ESC}/") and (vault_dir / doc["path"]).read_bytes() == PDF
    f = client.get(doc["url"])
    assert f.status_code == 200 and f.content == PDF and f.headers["content-type"] == "application/pdf"
    assert f.headers["content-disposition"].startswith("inline") and f.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"{base}/{doc['id']}").json()["revision_note"] == "layout match only"

    img = client.post(base, files={"file": ("conn.png", PNG, "image/png")}, data={"type": "pinout"}).json()
    assert client.get(img["url"]).headers["content-type"] == "image/png"
    txt = client.post(f"/api/drones/{DRONE}/docs", files={"file": ("diff.txt", b"set a = 1\n")}).json()
    assert client.get(txt["url"]).headers["content-type"].startswith("text/plain")
    # type filter
    assert [d["id"] for d in client.get(base, params={"type": "pinout"}).json()] == [img["id"]]
    assert [d["id"] for d in client.get(base).json()] == [doc["id"], img["id"]]
    assert client.get(base, params={"type": "bogus"}).status_code == 400
    # the drone sees its own docs plus its parts' docs, grouped by part
    for path in (f"/api/drones/{DRONE}/docs", f"/api/drones/{DRONE}/workspace"):
        g = client.get(path).json()
        g = g.get("docs", g)
        assert [d["id"] for d in g["drone"]] == [txt["id"]] and "pinout" in g["types"]
        assert [(p["id"], len(p["docs"])) for p in g["parts"]] == [(ESC, 2)]
    g = client.get(f"/api/drones/{DRONE}/docs", params={"type": "manual"}).json()
    assert [d["id"] for p in g["parts"] for d in p["docs"]] == [doc["id"]] and g["drone"] == []

    assert client.post(f"{base}/{doc['id']}/delete").json() == {"ok": True, "deleted": doc["id"]}
    assert client.get(doc["url"]).status_code == 404 and not (vault_dir / doc["path"]).exists()
    assert client.delete(f"{base}/{img['id']}").status_code == 200
    assert client.get(base).json() == [] and clean(vault_dir)


def test_api_rejections(client, vault_dir, monkeypatch):
    base = f"/api/parts/{FC}/docs"
    assert client.post(base, data={"type": "pinout"}).status_code == 400  # no file
    assert client.post(base, files={"file": ("x.svg", b"<svg/>")}).status_code == 400
    assert client.post(base, files={"file": ("x.pdf", b"plain text")}).status_code == 400
    assert client.post(base, files={"file": ("x.png", PNG)}, data={"type": "selfie"}).status_code == 400
    assert client.post("/api/parts/nope/docs", files={"file": ("x.png", PNG)}).status_code == 404
    assert client.post("/api/repairs/R-0001/docs", files={"file": ("x.png", PNG)}).status_code == 404
    assert client.get("/api/drones/nope/docs").status_code == 404
    # traversal through the URL: encoded slashes / dot-dot never resolve to a vault file
    d = client.post(base, files={"file": ("../../evil.png", PNG)}).json()
    assert d["path"].startswith(f"docs/parts/{FC}/") and not (vault_dir.parent / "evil.png").exists()
    for bad in ("..%2Fdocs.yaml", "docs.yaml", "..%2F..%2F..%2Fparts.yaml", "%2e%2e%2f%2e%2e%2ffleet.json"):
        assert client.get(f"{base}/{bad}/file").status_code == 404, bad
        assert client.post(f"{base}/{bad}/delete").status_code == 404, bad
    assert client.get(f"/api/parts/..%2F..%2Fphotos/docs").status_code == 404
    assert client.get(f"/api/parts/%2e%2e/docs").status_code == 404
    # size cap (25 MB in production; shrunk here)
    from app.routes import api
    monkeypatch.setattr(api, "DOC_MAX_BYTES", 32)
    monkeypatch.setattr(vaultmod, "DOC_MAX_BYTES", 32)
    r = client.post(base, files={"file": ("big.png", PNG)})
    assert r.status_code == 400 and "larger than" in r.json()["error"]
    assert [x["id"] for x in client.get(base).json()] == [d["id"]] and clean(vault_dir)


def test_default_size_cap_is_25_mb():
    assert vaultmod.DOC_MAX_BYTES == 25 * 1024 * 1024
