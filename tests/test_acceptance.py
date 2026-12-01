"""Acceptance tests 1–15 (test_accept_XX_*) on a temp copy of the synthetic fixture vault."""
from __future__ import annotations

import difflib
import re
import shutil
import subprocess
import sys
import time

import pytest

from app import bfparse
from app import vault as V
from app.config import Settings
from app.snapshot import SnapshotRunner
from tests.conftest import FIXTURE, GOLDEN, ROOT, STUBS, make_settings

CFG = FIXTURE / "configs"
M4_OLD = CFG / "demo-5in" / "2026-01-10_180500.txt"
M4_NEW = CFG / "demo-5in" / "2026-01-10_183000.txt"


# 1 ------------------------------------------------------------------------------------------------
def test_accept_01_pytest_runs_and_coverage_is_measured_by_command():
    """Coverage ≥ 85 % for vault.py/bfparse.py is asserted by the check command in the README:
    `pytest -q --cov=app.vault --cov=app.bfparse --cov-fail-under=85`."""
    assert (ROOT / "app" / "vault.py").exists() and (ROOT / "app" / "bfparse.py").exists()


# 2 ------------------------------------------------------------------------------------------------
def test_accept_02_parser_every_fixture_dump():
    dumps = sorted(CFG.glob("*/*.txt"))
    assert len(dumps) >= 4
    for p in dumps:
        d = bfparse.parse_dump(p.read_text())
        assert d.board_name, p
        assert d.version and re.match(r"\d{4}\.\d+\.\d+", d.version), p
        assert d.failsafe_procedure
        for a in d.aux:
            assert a.mode_name and a.aux.startswith("AUX")
    m4 = bfparse.parse_dump(M4_NEW.read_text())
    assert m4.board_name == "MATEKF722SE"
    by = {a.mode_name: a.aux for a in m4.aux}
    assert by["ARM"] == "AUX1"
    assert by["PREARM"] == "AUX5"
    assert m4.master["failsafe_procedure"] == "GPS-RESCUE"
    assert [s.functions for s in m4.serial] == [["MSP", "VTX_MSP"], ["RX_SERIAL"], ["GPS"]]


# 3 ------------------------------------------------------------------------------------------------
def test_accept_03_diff_matches_golden():
    """The snapshot diff is pinned by golden files (tests/fixtures/golden), which were produced by an
    independent implementation of the documented rule: keep configuration lines, drop `resource` and
    `# Betaflight` lines, list removed lines first (old order) and then added lines (new order)."""
    old, new = M4_OLD.read_text(), M4_NEW.read_text()
    golden = (GOLDEN / "changes-demo-5in.txt").read_text().splitlines()
    ours = bfparse.changes(old, new)
    assert set(golden) == set(ours)
    assert golden == ours  # order too
    assert len(ours) == 41
    assert ours[0] == "- set failsafe_procedure = DROP" and ours[1] == "+ beacon RX_SET"
    assert bfparse.cfg_lines(new) == (GOLDEN / "cfg-lines-demo-5in.txt").read_text().splitlines()
    # the 3.5" pair as well
    vo = sorted((CFG / "demo-3in").glob("*.txt"))
    assert bfparse.changes(vo[0].read_text(), vo[1].read_text()) == (GOLDEN / "changes-demo-3in.txt").read_text().splitlines()


# 4 ------------------------------------------------------------------------------------------------
def test_accept_04_surgical_edits_exact_hunks(vault):
    note = vault.note_path("demo-5in")
    before = note.read_text()
    issues = vault.issues("demo-5in")
    assert len(issues) == 6 and not issues[2].done
    vault.toggle_issue("demo-5in", 2)
    after = note.read_text()
    diff = list(difflib.unified_diff(before.splitlines(True), after.splitlines(True), n=0, lineterm=""))
    body = [l for l in diff if l.startswith(("-", "+")) and not l.startswith(("---", "+++"))]
    assert body == ["-- [ ] Re-check the camera tilt setting after fitting the new mount.\n",
                    "+- [x] Re-check the camera tilt setting after fitting the new mount.\n"]
    assert len(after) == len(before)  # same length: " " -> "x"
    before = after
    vault.add_changelog("demo-5in", "test entry", date=V.dt.date(2026, 1, 12))
    after = note.read_text()
    diff = list(difflib.unified_diff(before.splitlines(True), after.splitlines(True), n=0, lineterm=""))
    body = [l for l in diff if l.startswith(("-", "+")) and not l.startswith(("---", "+++"))]
    assert body == ["+- **2026-01-12** test entry\n"]
    assert "## Changelog\n- **2026-01-12** test entry\n- **2026-01-10** snapshot" in after
    # two commits happened, one per write
    log = subprocess.run(["git", "-C", str(vault.path), "log", "--pretty=%s", "-2"], capture_output=True, text=True).stdout
    assert log.splitlines() == ["fleet-app: log demo-5in", "fleet-app: close issue demo-5in"]


def test_accept_04_unknown_sections_round_trip_identically():
    text = ("# Thing\n\n## Hardware\n- a\n\n## Totally custom section\nfree text\n  indented\n\n"
            "## Open issues\n- [ ] one\n- [x] two\n\n## Weird\n| a | b |\n|---|---|\n\n## Changelog\n- **2026-01-01** x\n")
    secs = V.parse_sections(text)
    assert [s.title for s in secs] == ["Thing", "Hardware", "Totally custom section", "Open issues", "Weird", "Changelog"]
    # level-2 sections tile the document after the H1 line: rebuilding them gives the text back byte-identically
    l2 = [s for s in secs if s.level == 2]
    rebuilt = "\n".join(l for s in l2 for l in s.lines)
    assert "# Thing\n\n" + rebuilt == text
    assert V.find_section(text, "Totally custom section").body == "free text\n  indented\n"
    # toggling only touches the one line; unknown sections are untouched
    new, _ = V.toggle_issue_text(text, 1)
    changed = [i for i, (a, b) in enumerate(zip(text.split("\n"), new.split("\n"))) if a != b]
    assert changed == [text.split("\n").index("- [x] two")]
    assert len(new.split("\n")) == len(text.split("\n"))


# 5 ------------------------------------------------------------------------------------------------
def test_accept_05_dirty_guard_409(client, vault_dir):
    note = vault_dir / "Demo 5in - Kestrel.md"
    original = note.read_text()
    note.write_text(original + "\n- obsidian edit in progress\n")
    dirty = note.read_text()
    r = client.post("/drone/demo-5in/issues/toggle", data={"index": "0"})
    assert r.status_code == 409
    assert note.read_text() == dirty
    r = client.post("/api/drones/demo-5in/changelog", json={"text": "x"})
    assert r.status_code == 409 and "uncommitted" in r.json()["error"]
    assert note.read_text() == dirty
    # other dirty files do not block writes to a clean file
    r = client.post("/api/repairs/R-0001/log", json={"text": "unrelated write"})
    assert r.status_code == 200
    # untracked (new) file counts as dirty too
    (vault_dir / "sites.yaml").write_text((vault_dir / "sites.yaml").read_text() + "# hand edit\n")
    r = client.post("/api/sites", json={"name": "New"})
    assert r.status_code == 409


# 6 ------------------------------------------------------------------------------------------------
def test_accept_06_yaml_round_trip_preserves_comments_and_order(vault):
    src = (FIXTURE / "parts.yaml").read_text()
    assert V.yaml_dumps(V.yaml_loads(src)) == src
    text = ("# header comment\n- id: A   # trailing\n  z_last: 1\n  a_first: 2\n  list: [x, y]  # flow\n\n"
            "# between\n- id: B\n  cells: [3.1, 3.0]\n")
    data = V.yaml_loads(text)
    assert V.yaml_dumps(data) == text
    data[0]["z_last"] = 5
    out = V.yaml_dumps(data)
    assert out == text.replace("z_last: 1", "z_last: 5")
    # through the vault: an edit keeps every comment in the file
    vault.update_part("d5-frame", {"notes": "edited"})
    after = (vault.path / "parts.yaml").read_text()
    for line in src.splitlines():
        if line.startswith("#"):
            assert line in after
    assert after.index("- id: d5-frame") < after.index("- id: d5-fc-f722")
    assert "  notes: edited\n" in after
    assert "# example listing, not a real shop" in after


# 7 ------------------------------------------------------------------------------------------------
def test_accept_07_snapshot_runner_stub_output(client):
    r = client.post("/snapshot/run", data={"note": "test"}, headers={"HX-Request": "true"})
    assert r.status_code == 200
    job_id = re.search(r"/snapshot/job/(\w+)", r.text)
    runner: SnapshotRunner = client.app.state.ctx.runner
    job = runner.get(job_id.group(1)) if job_id else runner.running() or list(runner.jobs.values())[-1]
    runner.wait(job, 10)
    assert job.done and job.returncode == 0 and not job.timed_out
    r = client.get(f"/snapshot/job/{job.id}")
    assert r.status_code == 200
    assert "detected:" in r.text and "Demo 5" in r.text
    assert "+ set failsafe_procedure = GPS-RESCUE" in r.text
    assert "- set failsafe_procedure = DROP" in r.text
    j = client.get(f"/api/snapshot/{job.id}").json()
    assert j["drone"] == "demo-5in" and j["craft"] == "Kestrel" and len(j["changes"]) == 3


def test_accept_07_snapshot_runner_times_out_cleanly():
    assert SnapshotRunner(STUBS / "fleet_sleep.sh").timeout == 90  # documented default
    assert Settings().snapshot_timeout == 90
    runner = SnapshotRunner(STUBS / "fleet_sleep.sh", timeout=1)  # same path, short clock for the test
    t0 = time.time()
    job = runner.start()
    runner.wait(job, 15)
    assert job.done and job.timed_out
    assert time.time() - t0 < 6
    info = job.parsed()
    assert "timed out" in info["message"]
    assert "reading FC..." in job.lines
    # the stub (and its sleep) are gone
    out = subprocess.run(["pgrep", "-f", "fleet_sleep.sh"], capture_output=True, text=True).stdout
    assert out.strip() == ""
    # runner is usable again
    ok = SnapshotRunner(STUBS / "fleet_ok.sh", timeout=10)
    j2 = ok.wait(ok.start(), 10)
    assert j2.returncode == 0 and j2.parsed()["drone"] == "demo-5in"


# 8 ------------------------------------------------------------------------------------------------
def test_accept_08_index_rebuilds_after_delete(client, settings):
    r = client.get("/search?q=multimeter")
    assert r.status_code == 200 and "R-0001" in r.text
    assert settings.db.exists()
    settings.db.unlink()
    assert not settings.db.exists()
    r = client.get("/search?q=multimeter")
    assert r.status_code == 200 and "R-0001" in r.text
    assert settings.db.exists()
    # API as well, and a vault edit shows up after the mtime changes
    assert any(h["ref"] == "R-0001" for h in client.get("/api/search?q=multimeter").json())
    client.post("/api/repairs/R-0001/log", json={"text": "found a zebra"})
    assert any(h["ref"] == "R-0001" for h in client.get("/api/search?q=zebra").json())


# 9 ------------------------------------------------------------------------------------------------
PAGES = ["/", "/drone/demo-5in", "/repairs", "/parts", "/batteries"]


def test_accept_09_smoke_pages_200(client):
    for p in PAGES + ["/drone/demo-3in", "/drone/demo-10in", "/drone/demo-whoop", "/repairs/R-0001", "/parts/d5-frame",
                      "/batteries/6S-1300-A", "/flights", "/sites", "/shopping", "/spend", "/qr", "/snapshot", "/setup",
                      "/search?q=frame", "/drone/demo-5in/remap", "/note/Demo radio", "/phase2/firmware",
                      "/flights/new", "/repairs/new?drone=demo-5in", "/parts/new"]:
        r = client.get(p)
        assert r.status_code == 200, (p, r.status_code, r.text[:300])
    for tab in ["overview", "config", "issues", "changelog", "repairs", "parts", "batteries", "flights", "checklists", "files"]:
        r = client.get(f"/drone/demo-5in?tab={tab}")
        assert r.status_code == 200, tab
    r = client.get("/qr/drone/demo-5in.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg")


def test_accept_09_token_redirects_without_cookie(token_client):
    for p in PAGES:
        r = token_client.get(p)
        assert r.status_code == 303, p
        assert r.headers["location"].startswith("/login?next=")
    assert token_client.get("/api/fleet").status_code == 401
    assert token_client.get("/static/style.css").status_code == 200
    r = token_client.post("/login", data={"token": "wrong", "next": "/"})
    assert r.status_code == 401
    r = token_client.post("/login", data={"token": "s3cret", "next": "/parts"})
    assert r.status_code == 303 and r.headers["location"] == "/parts"
    cookie = r.cookies["fleet_token"]
    assert cookie and cookie != "s3cret" and "s3cret" not in r.headers["set-cookie"]   # derived value, never the token
    assert token_client.get("/").status_code == 200                                     # the login cookie is kept by the client
    token_client.cookies.clear()
    token_client.cookies.set("fleet_token", "s3cret")                                   # the raw token is not a session
    assert token_client.get("/").status_code == 303
    token_client.cookies.clear()
    token_client.cookies.set("fleet_token", cookie)
    assert token_client.get("/").status_code == 200
    assert token_client.get("/api/fleet", headers={"Authorization": "Bearer s3cret"}).status_code == 200


# 10 -----------------------------------------------------------------------------------------------
def test_accept_10_no_external_asset_urls():
    hits = []
    for p in list((ROOT / "app" / "templates").rglob("*")) + list((ROOT / "app" / "static").rglob("*")):
        if p.is_file():
            for i, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
                if re.search(r"https?://", line):
                    hits.append(f"{p.relative_to(ROOT)}:{i}: {line.strip()[:80]}")
    assert hits == [], hits


# 11 -----------------------------------------------------------------------------------------------
def test_accept_11_systemd_unit_verifies(tmp_path):
    unit = ROOT / "deploy" / "fleet-app.service"
    assert unit.exists()
    text = unit.read_text()
    assert "FLEET_VAULT=" in text and "FLEET_TOKEN" in text and "FLEET_ALLOW_NO_TOKEN" in text
    if not shutil.which("systemd-analyze"):
        pytest.skip("systemd-analyze not available")
    # The shipped unit is a template: point its example paths at things that exist here, then verify it.
    assert "%h/fleet-app/.venv/bin/python" in text and "WorkingDirectory=%h/fleet-app" in text
    rendered = tmp_path / "fleet-app.service"
    rendered.write_text(text.replace("%h/fleet-app/.venv/bin/python", sys.executable).replace("WorkingDirectory=%h/fleet-app", f"WorkingDirectory={ROOT}"))
    r = subprocess.run(["systemd-analyze", "--user", "verify", str(rendered)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr + r.stdout


# 12 -----------------------------------------------------------------------------------------------
def test_accept_12_remap_helper():
    text = M4_NEW.read_text()
    res = bfparse.remap(text, "NEWBOARD", [f"UART{i}" for i in range(1, 7)], {"rx": "UART2", "msp": "UART1", "gps": "UART3"})
    serial = [l for l in res.text.splitlines() if l.startswith("serial ")]
    assert serial == ["serial UART1 131073 115200 57600 0 115200",
                      "serial UART2 64 115200 57600 0 115200",
                      "serial UART3 2 115200 57600 0 115200"]
    # exactly one line per used function group on the chosen UART
    funcs = {}
    for l in serial:
        sp = bfparse._parse_serial(l)
        for f in sp.functions:
            funcs.setdefault(f, []).append(sp.port)
    assert funcs == {"MSP": ["UART1"], "VTX_MSP": ["UART1"], "RX_SERIAL": ["UART2"], "GPS": ["UART3"]}
    assert not any(l.startswith(("resource", "board_name", "manufacturer_id", "mcu_id", "signature")) for l in res.text.splitlines())
    assert "set failsafe_procedure = GPS-RESCUE" in res.text
    for a in bfparse.parse_dump(text).aux:
        assert a.raw in res.text
    src_rp = [l for l in text.splitlines() if l.startswith("rateprofile ")]
    out_rp = [l for l in res.text.splitlines() if l.startswith("rateprofile ")]
    assert src_rp == out_rp
    for l in text.splitlines():
        if l.startswith("set ") and l.split("=")[0].strip()[4:] in ("rateprofile_name", "roll_rc_rate", "throttle_limit_percent"):
            assert l in res.text
    assert "save" not in [l.strip() for l in res.text.splitlines() if not l.startswith("#")]
    assert any("acc_calibration" in w for w in res.warnings)


# 13 -----------------------------------------------------------------------------------------------
def test_accept_13_lint_and_drift(vault):
    std = vault.standard_switches()
    assert ("AUX1", "ARM", False) in std
    for key in ("demo-5in", "demo-3in"):
        items = bfparse.lint(vault.latest_dump(key), std)
        assert items and not bfparse.drift_flags(items), key
        assert any(i.check == "failsafe_procedure" and i.level == "green" for i in items)
    text = M4_NEW.read_text().replace("aux 0 0 0 1700 2100 0 0", "aux 0 0 1 1700 2100 0 0")  # ARM -> AUX2
    items = bfparse.lint(bfparse.parse_dump(text), std)
    flags = bfparse.drift_flags(items)
    assert flags and any("ARM" in f.check and "AUX2" in f.detail and f.level == "red" for f in flags)
    # missing ARM is red
    text2 = M4_NEW.read_text().replace("aux 0 0 0 1700 2100 0 0\n", "")
    assert any(i.check == "ARM" and i.level == "red" for i in bfparse.lint(bfparse.parse_dump(text2), std))


# 14 -----------------------------------------------------------------------------------------------
def test_accept_14_flight_log_bumps_cycles_and_offers_repair(client, vault_dir):
    before = (vault_dir / "batteries.yaml").read_text()
    assert "cycles: 12             # incremented by flight logs or manually" in before
    r = client.post("/api/flights", json={"drone": "demo-5in", "battery": "6S-1300-A", "minutes": 3.5, "site": "home-field",
                                          "outcome": "drop", "notes": "dropped on the second punch"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] and j["repair_url"].startswith("/repairs/new?drone=demo-5in&title=drop")
    after = (vault_dir / "batteries.yaml").read_text()
    assert "cycles: 13             # incremented by flight logs or manually" in after
    assert "# EXAMPLE packs for tests only." in after and "# from the charger" in after
    assert "- id: 4S-850-B" in after
    fl = list((vault_dir / "flights" / "demo-5in").glob("*/flight.yaml"))
    assert len(fl) == 1 and "outcome: drop" in fl[0].read_text() and "duration_s: 210" in fl[0].read_text()
    assert "last_flown: 20" in (vault_dir / "sites.yaml").read_text()
    # the HTML form path shows the pre-filled repair link and the new-repair form carries the flight ref
    r = client.get(j["url"])
    assert r.status_code == 200 and "Open repair ticket" in r.text
    r = client.get(j["repair_url"])
    assert r.status_code == 200 and 'value="demo-5in" selected' in r.text
    # one commit
    log = subprocess.run(["git", "-C", str(vault_dir), "log", "--pretty=%s", "-1"], capture_output=True, text=True).stdout.strip()
    assert log == "fleet-app: flight demo-5in drop"
    # ok outcome, no battery, HTML form
    r = client.post("/flights", data={"drone": "demo-3in", "minutes": "5", "outcome": "ok"}, follow_redirects=False)
    assert r.status_code == 303 and "/flights/demo-3in/" in r.headers["location"]


# 15 -----------------------------------------------------------------------------------------------
def test_accept_15_fixture_parts_yaml_loads_clean():
    v = V.Vault(FIXTURE)   # read-only use of the fixture
    assert v.validate_parts() == []
    parts = v.parts()
    assert len(parts) >= 30
    keys = set(v.drone_keys())
    for p in parts:
        for fld in ("drone", "for_drone"):
            if p.get(fld):
                assert p[fld] in keys, (p["id"], fld)
        assert p["status"] in V.PART_STATUSES
        assert p["category"] in V.PART_CATEGORIES
    assert {p["id"] for p in parts} >= {"spare-fc-f722", "mcu-stm32f722", "cap-low-esr-50v", "silicone-wire-12awg"}
    assert all(p["status"] == "wishlist" for p in parts if p["id"] in ("spare-fc-f722", "mcu-stm32f722", "cap-low-esr-50v", "silicone-wire-12awg"))
