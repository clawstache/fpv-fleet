"""Snapshot import (browser Web Serial / paste).

The file name, skip-if-unchanged rule and changelog block are a format other tools rely on, so they
are pinned by golden files in tests/fixtures/golden. The goldens were produced by an independent
implementation of the documented rules, not by app.bfparse.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from app.vault import BadInput, Vault
from tests.conftest import GOLDEN, make_vault

NOTE_5IN = "Demo 5in - Kestrel.md"
WHEN = dt.datetime(2026, 1, 12, 9, 0, 0)


def golden(name: str) -> str:
    return (GOLDEN / name).read_text()


def test_import_new_changes_matches_golden(vault_dir: Path):
    v = Vault(vault_dir)
    snaps = v.snapshots("demo-5in")
    text = snaps[-1].read_text().replace("set crashflip_rate = 12", "set crashflip_rate = 20")
    when = dt.datetime(2026, 1, 13, 10, 0, 0)
    res = v.import_snapshot(text, note="browser test", now=when)
    assert res["key"] == "demo-5in" and not res["skipped"]
    assert res["file"] == "2026-01-13_100000.txt"
    assert (vault_dir / "configs/demo-5in/2026-01-13_100000.txt").read_text() == text
    assert res["changes"] == ["- set crashflip_rate = 12", "+ set crashflip_rate = 20"]
    note = v.note_text("demo-5in")
    assert "- **2026-01-13** snapshot `2026-01-13_100000.txt`" in note and "— browser test" in note
    assert "    - `+ set crashflip_rate = 20`" in note
    assert not v.git("status", "--porcelain").stdout.strip()  # committed
    assert "snapshot 2026-01-13_100000" in v.git("log", "-1", "--pretty=%s").stdout


def test_import_unchanged_is_skipped(vault_dir: Path):
    v = Vault(vault_dir)
    last = v.snapshots("demo-3in")[-1]
    res = v.import_snapshot(last.read_text().replace("\n", "\r\n"))
    assert res["skipped"] and res["file"] is None
    assert res["summary"] == f"no config change since {last.name}"
    assert len(v.snapshots("demo-3in")) == 2


def test_import_rejects_garbage_and_unknown(vault_dir: Path):
    v = Vault(vault_dir)
    with pytest.raises(BadInput):
        v.import_snapshot("hello")
    unknown = "# version\n# Betaflight / NOPE (NOPE) 2025.12.1\n# diff all\nboard_name NOPEBOARD\nset craft_name = Ghost\n"
    with pytest.raises(BadInput):
        v.import_snapshot(unknown)
    res = v.import_snapshot(unknown, key="demo-whoop", now=dt.datetime(2026, 1, 13, 11, 0, 0))
    assert res["summary"] == "first snapshot" and res["key"] == "demo-whoop"
    with pytest.raises(BadInput, match="too large"):
        v.import_snapshot("# diff all\nboard_name X\n" + "set a = 1\n" * 300000)


def test_import_routes(client, vault_dir: Path):
    v = Vault(vault_dir)
    text = v.snapshots("demo-5in")[-1].read_text().replace("set crashflip_rate = 12", "set crashflip_rate = 25")
    r = client.post("/snapshot/import", data={"text": text, "note": "route"}, headers={"HX-Request": "true"})
    assert r.status_code == 200 and "Saved" in r.text
    r = client.post("/api/snapshot/import", json={"text": text})
    assert r.status_code == 200 and r.json()["skipped"] is True
    r = client.post("/api/snapshot/import", json={"text": "junk"})
    assert r.status_code == 400
    page = client.get("/snapshot")
    assert page.status_code == 200 and "ws-read" in page.text and "webserial.js" in page.text


def test_import_changelog_block_byte_identical_to_golden(tmp_path: Path):
    """One changed value: the note gains exactly the golden block right under `## Changelog`, the dump
    is stored verbatim under the timestamped name, and both land in one commit."""
    d = make_vault(tmp_path, seed=False)
    v = Vault(d)
    before = (d / NOTE_5IN).read_text()
    src = v.snapshots("demo-5in")[-1].read_text()
    text = src.replace("set crashflip_rate = 12", "set crashflip_rate = 30")
    res = v.import_snapshot(text, note="same note", now=WHEN)
    head, tail = before.split("## Changelog\n", 1)
    assert (d / NOTE_5IN).read_text() == head + "## Changelog\n" + golden("import-block-small.md") + tail
    assert (d / "configs/demo-5in/2026-01-12_090000.txt").read_text() == text
    assert res["summary"] == "2 line(s) changed" and res["file"] == "2026-01-12_090000.txt"
    assert v.git("log", "-1", "--pretty=%s").stdout.strip() == "demo-5in: snapshot 2026-01-12_090000 (fleet-app import)"
    changed = sorted(v.git("diff", "--name-only", "HEAD^", "HEAD").stdout.splitlines())
    assert changed == sorted(['"Demo 5in - Kestrel.md"', "configs/demo-5in/2026-01-12_090000.txt"]) or \
        changed == sorted([NOTE_5IN, "configs/demo-5in/2026-01-12_090000.txt"])


def test_import_more_than_40_changes_matches_golden(tmp_path: Path):
    """41 changed lines: the block lists the first 40 and one overflow line, exactly as in the golden."""
    d = make_vault(tmp_path, seed=False)
    v = Vault(d)
    first, second = v.snapshots("demo-5in")
    new = second.read_text()
    second.unlink()                                   # the vault now only has the first snapshot
    note = d / NOTE_5IN
    note.write_text("# Demo\n\n## Changelog\n")
    v.git("add", "-A")
    v.git("-c", "user.name=test", "-c", "user.email=test@localhost", "commit", "-q", "-m", "only the first snapshot")
    res = v.import_snapshot(new, now=WHEN)
    assert len(res["changes"]) == 41 and res["changes"] == golden("changes-demo-5in.txt").splitlines()
    assert note.read_text() == "# Demo\n\n## Changelog\n" + golden("import-block-overflow.md")


def test_overflow_line_names_a_page_that_shows_the_whole_diff(tmp_path: Path):
    """The "…N more" line points at the app's own diff view, and that URL really lists all 41 changes."""
    import html
    import re

    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.conftest import make_settings

    d = make_vault(tmp_path, seed=False)
    v = Vault(d)
    first, second = v.snapshots("demo-5in")
    new = second.read_text()
    v.write_files({}, "drop the second snapshot", remove=[v.rel(second)])
    res = v.import_snapshot(new, now=WHEN)
    line = next(l for l in (d / NOTE_5IN).read_text().splitlines() if "more (" in l)
    url = re.fullmatch(r"    - …1 more \(full diff: `(/drone/[^`]+)`\)", line).group(1)
    assert url == f"/drone/demo-5in?tab=config&a={first.name}&b={res['file']}"
    with TestClient(create_app(make_settings(d, tmp_path))) as c:
        for prefix in ("", "/classic"):                     # the classic UI is mounted at both
            page = c.get(prefix + url)
            assert page.status_code == 200
            assert "41 changes" in page.text
            for change in res["changes"]:
                assert html.escape(change) in page.text


def test_import_first_snapshot_matches_golden(vault_dir: Path):
    """A drone without snapshots: `first snapshot`, no change lines; a note without a Changelog gains one."""
    v = Vault(vault_dir)
    text = v.snapshots("demo-5in")[-1].read_text()
    note = vault_dir / "Demo 10in long range.md"
    before = note.read_text()
    res = v.import_snapshot(text, note="bench", key="demo-10in", now=WHEN)
    assert res["summary"] == "first snapshot" and res["changes"] == [] and res["file"] == "2026-01-12_090000.txt"
    head, tail = before.split("## Changelog\n", 1)
    assert note.read_text() == head + "## Changelog\n" + golden("import-block-first.md") + tail
    bare = "# T\n"
    assert Vault.__module__ and __import__("app.vault", fromlist=["x"]).add_changelog_text(bare, golden("import-block-first.md")) == \
        "# T\n\n## Changelog\n" + golden("import-block-first.md")
