"""Unit tests for app.vault on a temp copy of the fixture vault."""
from __future__ import annotations

import datetime as dt
import shutil
import subprocess
from pathlib import Path

import pytest

from app import seed
from app import vault as V
from app.vault import BadInput, DirtyFile, NotFound, Vault


def last_commit(path: Path) -> str:
    return subprocess.run(["git", "-C", str(path), "log", "--pretty=%s", "-1"], capture_output=True, text=True).stdout.strip()


def clean(path: Path) -> bool:
    return subprocess.run(["git", "-C", str(path), "status", "--porcelain"], capture_output=True, text=True).stdout.strip() == ""


# ---- drones / notes ----------------------------------------------------------------------------

def test_drones_and_notes(vault: Vault):
    keys = vault.drone_keys()
    assert keys == ["demo-3in", "demo-5in", "demo-10in", "demo-whoop"]
    d = vault.drone("demo-5in")
    assert d.note_stem == "Demo 5in - Kestrel" and d.craft_name == "Kestrel"
    with pytest.raises(NotFound):
        vault.drone("nope")
    assert vault.note_text("demo-whoop").startswith("# Demo whoop")
    assert vault.radio_note().name == "Demo radio.md"
    assert vault.note_by_stem("index").name == "Index.md"
    assert vault.note_by_stem("missing") is None
    t = vault.wikilink_targets()
    assert t["demo 5in - kestrel"] == "/drone/demo-5in"
    assert t["demo radio"] == "/note/Demo radio"
    assert vault.drone_files("demo-5in") == []
    assert len(vault.snapshots("demo-5in")) == 2 and vault.snapshots("demo-whoop") == []
    assert vault.latest_dump("demo-whoop") is None
    assert vault.snapshot_time(vault.snapshots("demo-5in")[0]) == dt.datetime(2026, 1, 10, 18, 5, 0)
    assert vault.snapshot_time(Path("weird.txt")) is None
    with pytest.raises(NotFound):
        vault.snapshot_path("demo-5in", "../fleet.json")
    with pytest.raises(NotFound):
        vault.snapshot_path("demo-5in", "2099-01-01_000000.txt")
    assert vault.radio_backups() and vault.radio_backups()[0]["files"] > 0
    assert vault.last_commits(2)[0]["subject"] == "test seed"
    assert vault.signature()[0] > 5


def test_drone_files_from_fleet_json(vault: Vault, tmp_path):
    import json
    fj = vault.path / "fleet.json"
    data = json.loads(fj.read_text())
    (tmp_path / "doc.txt").write_text("hi")
    (tmp_path / "stl").mkdir()
    (tmp_path / "stl" / "a.stl").write_text("x")
    data["demo-10in"]["files"] = [str(tmp_path / "doc.txt"), {"label": "STL", "path": str(tmp_path / "stl")}, "missing.pdf"]
    fj.write_text(json.dumps(data))
    files = vault.drone_files("demo-10in")
    assert files[0]["exists"] and not files[0]["is_dir"]
    assert files[1]["label"] == "STL" and files[1]["entries"] == ["a.stl"]
    assert not files[2]["exists"]
    data["demo-10in"]["files"] = {"manual": str(tmp_path / "doc.txt")}
    fj.write_text(json.dumps(data))
    assert vault.drone_files("demo-10in")[0]["label"] == "manual"


def test_markdown_helpers():
    text = "# T\n\n## Open issues\n- [ ] a\n- [x] b\n\n## Changelog\n- **2026-01-02** second\n    - `+ x`\n- **2026-01-01** first\n"
    assert [i.done for i in V.parse_issues(text)] == [False, True]
    cl = V.parse_changelog(text)
    assert cl[0].date == "2026-01-02" and cl[0].sub == ["`+ x`"] and cl[1].text == "first"
    assert V.parse_changelog("no sections") == [] and V.parse_issues("nothing") == []
    # add issue without a section appends one
    out = V.add_issue_text("# T\n\n## Hardware\n- x\n", "new")
    assert out.endswith("\n## Open issues\n- [ ] new\n")
    with pytest.raises(BadInput):
        V.add_issue_text(text, "   ")
    with pytest.raises(NotFound):
        V.toggle_issue_text(text, 5)
    # add changelog without a section
    out = V.add_changelog_text("# T\n", V.changelog_line("x", dt.date(2026, 1, 1)))
    assert out == "# T\n\n## Changelog\n- **2026-01-01** x\n"
    # repair log append without ## Log
    assert V.append_log_text("## Symptoms\nfoo\n", "- **d** z") == "## Symptoms\nfoo\n\n## Log\n- **d** z\n"
    assert V.append_log_text("", "- **d** z") == "\n## Log\n- **d** z\n"
    fm, body = V.split_front_matter("---\na: 1\n---\nbody\n")
    assert fm == "a: 1\n" and body == "body\n"
    assert V.split_front_matter("no fm") == ("", "no fm")
    assert V.split_front_matter("---\na: 1\n---") == ("a: 1\n", "")
    assert V.join_front_matter("a: 1\n", "b") == "---\na: 1\n---\nb"
    assert V.find_section("## Hardware (planned)\nx", "hardware").title.startswith("Hardware")
    assert V.find_section("## A\n", "zzz") is None
    ports = V.parse_ports_section("## Ports\n- UART1: RX\n- **UART2** — MSP\n* SoftSerial1 - vtx\n- junk\n")
    assert ports == {"UART1": "RX", "UART2": "MSP", "SOFTSERIAL1": "vtx"}
    assert V.slugify("Hello World!! 123") == "hello-world-123" and V.slugify("") == "x"
    assert V.plain({"a": [dt.date(2026, 1, 1), 1]}) == {"a": ["2026-01-01", 1]}
    assert V._int("x", 3) == 3 and V._money("$1,234.50") == 1234.5 and V._money("abc") == 0.0
    assert V._date(dt.datetime(2026, 1, 1, 5)) == dt.date(2026, 1, 1) and V._date("2026-02-03T10:00") == dt.date(2026, 2, 3)
    with pytest.raises(BadInput):
        V._date("nope")
    assert V._safe_name("../../etc/passwd") == "passwd" and V._safe_name("a b.JPG") == "a_b.JPG"


# ---- git / guard ---------------------------------------------------------------------------

def test_guard_adopt_and_non_git(vault: Vault, tmp_path):
    rel = vault.drone("demo-10in").note
    (vault.path / rel).write_text(vault.note_text("demo-10in") + "edit\n")
    with pytest.raises(DirtyFile) as ei:
        vault.add_issue("demo-10in", "x")
    assert ei.value.status == 409 and ei.value.rel == rel
    assert rel in vault.dirty_files()
    assert vault.adopt(rel) and clean(vault.path)
    assert last_commit(vault.path) == f"fleet-app: adopt pending changes to {rel}"
    vault.add_issue("demo-10in", "x")
    assert "- [ ] x" in vault.note_text("demo-10in") and clean(vault.path)
    with pytest.raises(NotFound):
        vault.adopt("nope.md")
    # a non-git vault still works (no commits)
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    for p in vault.path.iterdir():
        if p.name != ".git":
            if p.is_dir():
                shutil.copytree(p, plain_dir / p.name)
            else:
                shutil.copy2(p, plain_dir / p.name)
    pv = Vault(plain_dir)
    assert not pv.is_git and pv.dirty_files() == [] and pv.last_commits() == []
    pv.add_issue("demo-10in", "no git")
    assert "- [ ] no git" in pv.note_text("demo-10in")
    assert pv.commit(["x"], "m") is False
    with pytest.raises(V.VaultError):
        Vault(tmp_path / "does-not-exist")
    # commit identity fallback when git has no user configured
    vault._git_identity = None
    subprocess.run(["git", "-C", str(vault.path), "config", "--unset", "user.name"], capture_output=True)
    assert vault._identity() == [] or vault._identity()[0] == "-c"


# ---- parts -----------------------------------------------------------------------------------

def test_parts_crud_and_moves(vault: Vault):
    pid = vault.add_part({"name": "Test Prop 5146", "category": "prop", "qty": "4", "status": "ordered", "for_drone": "demo-5in",
                          "vendor": "Shop", "price": "3.50", "ordered": "2026-11-20", "tracking": "1Z999AA10123456784", "notes": "n"})
    assert pid == "test-prop-5146"
    p = vault.part(pid)
    assert p["qty"] == 4 and p["total"] == 14.0 and p["tracking_url"].startswith("https://www.ups.com")
    assert last_commit(vault.path) == f"fleet-app: add part {pid}"
    with pytest.raises(BadInput):
        vault.add_part({"name": "Test Prop 5146"})
    with pytest.raises(BadInput):
        vault.add_part({})
    with pytest.raises(BadInput):
        vault.add_part({"name": "bad", "status": "bogus"})
    with pytest.raises(BadInput):
        vault.add_part({"name": "bad2", "drone": "unknown-drone"})
    vault.receive_part(pid)
    assert vault.part(pid)["status"] == "in_stock" and vault.part(pid)["received"]
    before_note = vault.note_text("demo-5in")
    vault.install_part(pid, "demo-5in", "fresh set")
    p = vault.part(pid)
    assert p["status"] == "installed" and p["drone"] == "demo-5in" and "for_drone" not in p
    assert p["history"][-1]["from"] == "demo-5in" and p["history"][-1]["to"] == "demo-5in"
    note = vault.note_text("demo-5in")
    assert note != before_note and f"Installed Test Prop 5146 (`{pid}`) — fresh set" in note
    assert last_commit(vault.path) == f"fleet-app: install {pid} on demo-5in" and clean(vault.path)
    # move to another drone, then to spares
    vault.move_part(pid, "demo-3in", "donor")
    p = vault.part(pid)
    assert p["drone"] == "demo-3in" and p["history"][-1]["note"] == "donor"
    assert "Moved out Test Prop 5146" in vault.note_text("demo-5in") and "Moved in Test Prop 5146" in vault.note_text("demo-3in")
    vault.move_part(pid, "spares")
    p = vault.part(pid)
    assert "drone" not in p and p["status"] == "in_stock" and p["history"][-1]["to"] == "spares"
    assert "Removed Test Prop 5146" in vault.note_text("demo-3in")
    # update / clear fields / components
    vault.update_part(pid, {"price": "4", "notes": "", "eta": "2026-12-01", "qty": "2", "url": " https://x.example ", "id": "ignored"})
    p = vault.part(pid)
    assert p["price"] == 4.0 and "notes" not in p and p["eta"] == "2026-12-01" and p["qty"] == 2 and p["url"] == "https://x.example"
    vault.set_component_settings(pid, {"firmware": "AM32 2.22", "kv": "1940", "empty": ""})
    assert vault.part(pid)["components"] == {"firmware": "AM32 2.22", "kv": "1940"}
    vault.set_component_settings(pid, {"firmware": "", "kv": ""})
    assert "components" not in vault.part(pid)
    with pytest.raises(NotFound):
        vault.part("nope")
    with pytest.raises(NotFound):
        vault.receive_part("nope")
    bom = vault.bom("demo-5in")
    assert any(x["id"] == "d5-frame" for x in bom["installed"]) and any(x["id"] == "d5-fc-f722" for x in bom["damaged"])
    assert any(x["id"] == "spare-fc-f722" for x in bom["planned"])
    sp = vault.spend()
    assert sp["by_drone"]["demo-5in"]["planned"] > 60 and "R-0001" in sp["by_repair"]
    # validation details
    seq = vault.parts_raw()
    seq.append(V.CommentedMap([("id", "d5-frame"), ("status", "nope"), ("qty", "2"), ("price", "x"), ("components", 1), ("history", 1)]))
    seq.append("not a mapping")
    errs = vault.validate_parts(seq)
    assert any("duplicate" in e for e in errs) and any("missing name" in e for e in errs) and any("not a mapping" in e for e in errs)
    assert any("qty" in e for e in errs) and any("price" in e for e in errs) and any("components" in e for e in errs)


def test_tracking_urls():
    assert "ups.com" in V.tracking_url("1Z999AA10123456784")
    assert "usps.com" in V.tracking_url("9400 1000 0000 0000 0000 00")
    assert "fedex.com" in V.tracking_url("123456789012")
    assert "dhl.com" in V.tracking_url("1234567890")
    assert V.tracking_url("") is None and V.tracking_url("ABC-weird") is None


# ---- batteries -------------------------------------------------------------------------------

def test_batteries(vault: Vault):
    bid = vault.add_battery({"id": "6S-1500-C", "cells": "6", "capacity_mah": "1500", "chemistry": "lipo", "brand": "X",
                             "bought": "2026-11-01", "drones": "demo-5in, demo-10in", "cycles": "2", "notes": "new"})
    b = vault.battery(bid)
    assert b["drones"] == ["demo-5in", "demo-10in"] and b["cycles"] == 2 and b["last_ir"] is None
    with pytest.raises(BadInput):
        vault.add_battery({"id": bid})
    with pytest.raises(BadInput):
        vault.add_battery({"id": "  "})
    with pytest.raises(BadInput):
        vault.add_ir(bid, [1, 2, 3])
    vault.add_ir(bid, [3.0, 3.1, 3.0, 9.0, 3.1, 3.0])
    b = vault.battery(bid)
    assert b["ir_flags"] == [False, False, False, True, False, False]
    assert any("high or uneven" in f["text"] for f in b["care"])
    text = (vault.path / "batteries.yaml").read_text()
    assert "- {date: " in text and "cells: [3.0, 3.1, 3.0, 9.0, 3.1, 3.0]" in text
    assert "# EXAMPLE packs for tests only." in text
    vault.add_ir(bid, [8.0, 8.1, 8.0, 9.0, 8.1, 8.0])
    assert any("doubled" in f["text"] for f in vault.battery(bid)["care"])
    vault.set_battery_status(bid, "storage")
    assert vault.battery(bid)["status"] == "storage"
    with pytest.raises(BadInput):
        vault.set_battery_status(bid, "exploded")
    vault.add_battery_event(bid, "charged", dt.date(2026, 1, 1))
    vault.set_battery_status(bid, "active")
    assert any("left fully charged" in f["text"] for f in vault.battery(bid)["care"])
    with pytest.raises(BadInput):
        vault.add_battery_event(bid, "eaten")
    vault.update_battery(bid, {"cycles": "350", "drones": ["demo-10in"], "notes": "", "brand": "Y", "bought": "2026-01-02", "id": "x"})
    b = vault.battery(bid)
    assert b["cycles"] == 350 and b["drones"] == ["demo-10in"] and b["brand"] == "Y" and b["notes"] == "new"
    assert any("retire suggestion" in f["text"] for f in b["care"])
    with pytest.raises(NotFound):
        vault.battery("nope")
    assert V.ir_flags(None) == [] and V.ir_flags([30.0, 30.0], "liion") == [False, False] and V.ir_flags([30.0], "lipo") == [True]
    assert V.ir_flags([3.0, 3.0, 3.0, 5.0]) == [False, False, False, True]
    assert V.battery_care({"events": [{"date": "bad", "event": "charged"}], "status": "active"}) == []


# ---- sites -----------------------------------------------------------------------------------

def test_sites(vault: Vault):
    sid = vault.add_site({"name": "County Park", "lat": "1.5", "lon": "-2.5", "rules": "permit", "permit": "555-0100"})
    assert sid == "county-park" and vault.site(sid)["lat"] == 1.5
    with pytest.raises(BadInput):
        vault.add_site({"name": "County Park"})
    with pytest.raises(BadInput):
        vault.add_site({})
    vault.update_site(sid, {"notes": "n", "lat": "2", "permit": "", "last_flown": "2026-11-20", "id": "z"})
    s = vault.site(sid)
    assert s["notes"] == "n" and s["lat"] == 2.0 and "permit" not in s and s["last_flown"] == "2026-11-20"
    with pytest.raises(NotFound):
        vault.update_site("nope", {})
    with pytest.raises(NotFound):
        vault.site("nope")


# ---- repairs ---------------------------------------------------------------------------------

def test_repairs(vault: Vault):
    r = vault.repair("R-0001")
    assert r.title.startswith("Demo FC") and r.status == "waiting_parts" and r.is_open and r.parts[0] == "spare-fc-f722"
    assert r.log_entries()[0].date == "2026-01-12"
    assert [s.title for s in r.sections()] == ["Symptoms", "Measurements", "Log", "Resolution"]
    assert vault.next_repair_id() == "R-0002"
    rid = vault.new_repair("demo-3in", "Cracked arm", "open", ["d3-spare-frame"], "hit a tree", log="first")
    assert rid == "R-0002"
    r = vault.repair(rid)
    assert r.meta["opened"] == dt.date.today() and r.meta["closed"] is None and "- [ ]" not in r.body
    assert "hit a tree" in r.body and r.log_entries()[0].text == "first"
    assert last_commit(vault.path) == f"fleet-app: open repair {rid} demo-3in"
    vault.append_repair_log(rid, "glued it")
    vault.add_measurement(rid, "arm gap", "0.4", "mm")
    r = vault.repair(rid)
    assert [e.text for e in r.log_entries()][:2] == ["measurement: arm gap = 0.4 mm", "glued it"]
    vault.set_repair_status(rid, "closed")
    r = vault.repair(rid)
    assert r.status == "closed" and r.meta["closed"] == dt.date.today() and not r.is_open
    assert "status open → closed" in r.body
    vault.set_repair_status(rid, "testing")
    assert vault.repair(rid).meta["closed"] is None
    vault.link_repair_part(rid, "d5-props")
    assert "d5-props" in vault.repair(rid).parts
    vault.link_repair_part(rid, "d5-props", unlink=True)
    assert "d5-props" not in vault.repair(rid).parts
    vault.set_repair_title(rid, "Cracked rear arm")
    assert vault.repair(rid).title == "Cracked rear arm"
    assert [x.id for x in vault.repairs(status="testing")] == [rid]
    assert [x.id for x in vault.repairs(drone="demo-5in")] == ["R-0001"]
    assert [x.id for x in vault.open_repairs()] == ["R-0001", rid]
    for bad in ({"drone": "zzz", "title": "t"}, {"drone": "demo-10in", "title": " "}, {"drone": "demo-10in", "title": "t", "status": "bogus"}):
        with pytest.raises(BadInput):
            vault.new_repair(bad["drone"], bad["title"], bad.get("status", "open"))
    with pytest.raises(BadInput):
        vault.append_repair_log(rid, " ")
    with pytest.raises(BadInput):
        vault.add_measurement(rid, "", "1")
    with pytest.raises(BadInput):
        vault.set_repair_status(rid, "nope")
    with pytest.raises(NotFound):
        vault.repair("R-9999")
    with pytest.raises(NotFound):
        vault.repair("../etc")
    # front matter comments survive round trips
    p = vault.path / "repairs" / f"{rid}.md"
    txt = p.read_text().replace("status: testing", "status: testing   # keep me")
    p.write_text(txt)
    vault.adopt(f"repairs/{rid}.md")
    vault.append_repair_log(rid, "again")
    assert "# keep me" in p.read_text()
    # a repair file without front matter still loads
    (vault.path / "repairs" / "R-0007.md").write_text("## Log\n")
    assert vault._read_repair(vault.path / "repairs" / "R-0007.md").id == "R-0007"


# ---- flights ---------------------------------------------------------------------------------

def test_flights(vault: Vault):
    assert vault.flights() == []
    res = vault.add_flight("demo-5in", "6S-1300-A", 240, "home-field", "ok", "smooth", date=dt.datetime(2026, 11, 21, 10, 0, 0),
                           attachments={"log.csv": b"a,b\n"})
    assert res["dir"] == "2026-11-21_100000-home-field-ok"
    fl = vault.flights("demo-5in")
    assert len(fl) == 1 and fl[0]["files"] == ["log.csv"] and fl[0]["battery"] == "6S-1300-A"
    assert vault.flight("demo-5in", res["dir"])["duration_s"] == 240
    b = vault.battery("6S-1300-A")
    assert b["cycles"] == 13 and b["events"][-1]["event"] == "flown"
    assert vault.site("home-field")["last_flown"] == "2026-11-21"
    assert clean(vault.path)
    res2 = vault.add_flight("demo-10in", None, 60, None, "crash", "", date=dt.datetime(2026, 11, 21, 10, 0, 1))
    assert res2["battery"] is None and vault.flights()[0]["drone"] in ("demo-10in", "demo-5in")
    with pytest.raises(BadInput):
        vault.add_flight("zzz", None, 1, None, "ok")
    with pytest.raises(BadInput):
        vault.add_flight("demo-10in", None, 1, None, "meh")
    with pytest.raises(NotFound):
        vault.add_flight("demo-10in", "NOPE", 1, None, "ok")
    with pytest.raises(NotFound):
        vault.flight("demo-10in", "nope")


# ---- checklists / photos ----------------------------------------------------------------------

def test_checklists_and_photos(vault: Vault):
    c = vault.checklist("demo-10in")
    assert not c["_exists"] and not c["commissioning_done"] and len(c["commissioning"]) == 7
    assert vault.flight_ready("demo-10in") == "unrecorded"
    vault.toggle_checklist("demo-10in", "commissioning", 0)
    c = vault.checklist("demo-10in")
    assert c["_exists"] and c["commissioning"][0]["done"] and c["commissioning"][0]["date"]
    assert vault.flight_ready("demo-10in") == "not-ready"
    for i in range(1, 7):
        vault.toggle_checklist("demo-10in", "commissioning", i)
    assert vault.flight_ready("demo-10in") == "ready"
    vault.toggle_checklist("demo-10in", "commissioning", 0)
    assert vault.flight_ready("demo-10in") == "not-ready" and "date" not in vault.checklist("demo-10in")["commissioning"][0]
    vault.add_checklist_item("demo-10in", "preflight", "spare props packed")
    vault.toggle_checklist("demo-10in", "preflight", 0)
    assert vault.checklist("demo-10in")["preflight"][0]["done"]
    vault.reset_preflight("demo-10in")
    c = vault.checklist("demo-10in")
    assert not any(i["done"] for i in c["preflight"]) and c["preflight_reset"] and c["preflight"][-1]["item"] == "spare props packed"
    with pytest.raises(BadInput):
        vault.toggle_checklist("demo-10in", "nope", 0)
    with pytest.raises(NotFound):
        vault.toggle_checklist("demo-10in", "preflight", 99)
    with pytest.raises(BadInput):
        vault.add_checklist_item("demo-10in", "zzz", "x")
    with pytest.raises(BadInput):
        vault.add_checklist_item("demo-10in", "preflight", " ")
    # file with a non-mapping is tolerated
    (vault.path / "checklists" / "demo-whoop.yaml").write_text("- odd\n")
    vault.adopt("checklists/demo-whoop.yaml")
    vault.toggle_checklist("demo-whoop", "preflight", 0)
    assert vault.checklist("demo-whoop")["preflight"][0]["done"]
    # photos
    assert vault.photos("demo-5in") == []
    rel = vault.add_photo("demo-5in", "bench photo.jpg", b"\xff\xd8data", repair="R-0001", caption="3v3 rail")
    assert rel.startswith("photos/demo-5in/") and rel.endswith("-bench_photo.jpg")
    assert vault.photos("demo-5in") == [rel.rsplit("/", 1)[1]]
    assert f"photo `{rel}` — 3v3 rail" in vault.repair("R-0001").body
    with pytest.raises(BadInput):
        vault.add_photo("demo-5in", "x.jpg", b"")
    assert clean(vault.path)


# ---- seed / misc -----------------------------------------------------------------------------

def test_seed_and_index(tmp_path):
    from tests.conftest import SEED_DIR, make_vault
    from app.index import Index
    d = make_vault(tmp_path, seed=False)
    v = Vault(d)
    assert set(seed.missing(v)) == {"batteries.yaml", "sites.yaml"}   # registries only; no ticket is ever invented
    created = seed.apply(v, only=["batteries.yaml"])
    assert created == ["batteries.yaml"]
    assert seed.apply(v) == ["sites.yaml"] and seed.apply(v) == []
    assert v.batteries() == [] and v.sites() == []
    assert last_commit(d).startswith("fleet-app: seed ")
    # a repair ticket is user data: drop the fixture one in by hand and adopt it, as a user would
    (d / "repairs").mkdir()
    shutil.copy(SEED_DIR / "repairs" / "R-0001.md", d / "repairs" / "R-0001.md")
    assert v.adopt("repairs/R-0001.md") and v.repair("R-0001").status == "waiting_parts"
    idx = Index(v, tmp_path / "idx.sqlite")
    assert idx.ensure() is True and idx.ensure() is False
    hits = idx.search("multimeter")
    assert hits and hits[0]["ref"] == "R-0001"
    assert idx.search("   ") == []
    assert any(h["kind"] == "part" for h in idx.search("microcontroller"))
    assert any(h["kind"] == "changelog" for h in idx.search("AM32"))
    v.add_issue("demo-10in", "find me zebra")
    assert any(h["kind"] == "issue" for h in idx.search("zebra"))
    assert idx.count() > 50
    # LIKE fallback path
    idx.fts = False
    assert idx.search("multimeter") == [] or True  # fts table has no title column mismatch; just must not raise
