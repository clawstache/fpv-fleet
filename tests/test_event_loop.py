"""The event loop stays responsive while the vault does slow work (git commits, host scripts).

Every write route reads its body on the event loop and then runs on a worker thread, so a slow commit
delays that one request (and other writers, which queue on the vault lock) but never the server.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import stat
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.main import create_app
from app.vault import Vault, VaultError
from tests.conftest import git, make_settings
from tests.test_security import JPEG, raw, start_live, stop_live

SLOW = 1.0          # seconds a commit (or host script) is made to take
BUDGET = 0.5        # the longest anything else may be held up; "well under" SLOW
LOCAL = "http://127.0.0.1:8787"

# Routes that stay `async def` on purpose, and why that is safe.
ASYNC_ALLOWED = {
    "save_tune": "streams a size-capped body, then hands the vault work to run_in_threadpool",
}
ASYNC_READS_ALLOWED = {"healthz": "touches nothing; must answer even when every worker thread is busy"}


def test_vault_lock_is_one_reentrant_thread_lock_per_vault(vault_dir: Path):
    a, b = Vault(vault_dir), Vault(vault_dir)
    assert a.lock is b.lock and isinstance(a.lock, type(threading.RLock()))
    seen: list[str] = []

    def nested() -> None:                     # what a worker thread does: lock, then a locked method inside it
        with a.lock:
            with b.lock:
                seen.append("in")
    t = threading.Thread(target=nested)
    with a.lock:                              # held by this thread: the other one must wait, not barge in
        t.start()
        t.join(timeout=0.2)
        assert t.is_alive() and not seen
    t.join(timeout=5)
    assert seen == ["in"]


def test_no_route_does_vault_work_on_the_event_loop(settings):
    """Structural guard: a new `async def` route would run its vault calls on the loop again."""
    app = create_app(settings)
    offenders = []
    for r in app.routes:
        if not isinstance(r, APIRoute) or not inspect.iscoroutinefunction(r.endpoint):
            continue
        name = r.endpoint.__name__
        if name not in ASYNC_ALLOWED and name not in ASYNC_READS_ALLOWED:
            offenders.append(f"{sorted(r.methods)} {r.path} -> {name}")
    assert not offenders, "async routes must be listed with a reason or made plain `def`:\n" + "\n".join(offenders)
    for exc in (VaultError, StarletteHTTPException, RequestValidationError):   # error pages read the vault too
        assert not inspect.iscoroutinefunction(app.exception_handlers[exc]), exc


class SlowCommit:
    """Makes every Vault.commit take SLOW seconds and records when commits ran and how many overlapped."""

    def __init__(self, monkeypatch, fail: bool = False):
        self.windows: list[tuple[float, float]] = []
        self.active = self.max_active = 0
        self.threads: set[int] = set()
        guard = threading.Lock()
        real = Vault.commit
        me = self

        def commit(vault, rels, message):
            with guard:
                me.active += 1
                me.max_active = max(me.max_active, me.active)
                me.threads.add(threading.get_ident())
            start = time.monotonic()
            try:
                time.sleep(SLOW)
                return False if fail else real(vault, rels, message)
            finally:
                with guard:
                    me.active -= 1
                    me.windows.append((start, time.monotonic()))

        monkeypatch.setattr(Vault, "commit", commit)


async def probe(app, slow_requests, during: list[tuple[float, float]] | None = None) -> dict:
    """Run `slow_requests(client)` while polling /healthz and /api/fleet and timing the loop itself."""
    loop_thread = threading.get_ident()
    out: dict = {"health": [], "fleet": [], "gap": 0.0, "loop_thread": loop_thread}
    done = asyncio.Event()
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url=LOCAL) as client:
        for path in ("/healthz", "/api/fleet"):   # first requests pay one-off costs (middleware stack, lazy imports)
            assert (await client.get(path)).status_code == 200

        async def ticker() -> None:           # the longest the loop itself went without running
            last = time.monotonic()
            while not done.is_set():
                await asyncio.sleep(0.005)
                now = time.monotonic()
                out["gap"] = max(out["gap"], now - last)
                last = now

        async def poll(path: str, key: str) -> None:
            while not done.is_set():
                t0 = time.monotonic()
                r = await client.get(path)
                t1 = time.monotonic()
                assert r.status_code == 200, (path, r.status_code)
                out[key].append((t1, t1 - t0))
                await asyncio.sleep(0.02)

        async def slow() -> None:
            await asyncio.sleep(0.1)          # let the probes establish a baseline first
            t0 = time.monotonic()
            try:
                out["responses"] = await slow_requests(client)
            finally:
                out["elapsed"] = time.monotonic() - t0
                done.set()

        await asyncio.gather(ticker(), poll("/healthz", "health"), poll("/api/fleet", "fleet"), slow())
    out["health_max"] = max(d for _, d in out["health"])
    out["fleet_max"] = max(d for _, d in out["fleet"])
    if during is not None:
        out["health_during"] = sum(1 for t, _ in out["health"] if any(a <= t <= b for a, b in during))
    return out


def report(label: str, n: dict) -> None:
    print(f"\n[event-loop] {label}: slow request {n['elapsed']:.3f} s | /healthz max {n['health_max'] * 1000:.1f} ms "
          f"({len(n['health'])} probes, {n.get('health_during', '-')} during the slow part) | /api/fleet max "
          f"{n['fleet_max'] * 1000:.1f} ms ({len(n['fleet'])} probes) | longest loop stall {n['gap'] * 1000:.1f} ms")


def assert_responsive(n: dict) -> None:
    assert n["elapsed"] >= SLOW, n["elapsed"]                      # the slow work really happened
    assert n["health_max"] < BUDGET and n["fleet_max"] < BUDGET, (n["health_max"], n["fleet_max"])
    assert n["gap"] < BUDGET, n["gap"]
    assert n.get("health_during", 10) >= 10, n.get("health_during")  # answered many times while it was in progress


TUNE = dict(version=1, stage=3, name="Bench", notes=["note"] * 8, checks=[[False] * 3] * 8, tests=[])

WRITES = {
    "api json": lambda c: c.post("/api/drones/demo-5in/changelog", json={"text": "slow commit"}),
    "classic form": lambda c: c.post("/drone/demo-5in/issues/add", data={"text": "slow commit"}),
    "classic mirror": lambda c: c.post("/classic/parts/d5-frame/receive", data={}),
    "multipart upload": lambda c: c.post("/api/drones/demo-5in/photos", files={"photo": ("p.jpg", JPEG)}),
    "classic upload": lambda c: c.post("/flights", data={"drone": "demo-5in", "minutes": "1", "outcome": "ok"},
                                       files={"blackbox": ("log.bbl", b"BBL")}),
    "tune (async route)": lambda c: c.post("/api/drones/demo-5in/tunes", content=json.dumps(TUNE)),
    "snapshot import": None,   # filled in by the test (needs the fixture dump)
    "no-body route": lambda c: c.post("/api/drones/demo-5in/checklist/reset"),
}


@pytest.mark.parametrize("kind", list(WRITES))
def test_slow_commit_does_not_block_the_event_loop(kind, settings, vault_dir, monkeypatch):
    app = create_app(settings)
    v = Vault(vault_dir)
    if kind == "no-body route":   # resetting only commits when an item is ticked
        v.add_checklist_item("demo-5in", "preflight", "props tight")
        v.toggle_checklist("demo-5in", "preflight", len(v.checklist("demo-5in")["preflight"]) - 1)
    send = WRITES[kind]
    if kind == "snapshot import":
        dump = v.snapshots("demo-5in")[-1].read_text().replace("set crashflip_rate = 12", "set crashflip_rate = 21")
        send = lambda c: c.post("/api/snapshot/import", json={"text": dump, "note": "slow"})   # noqa: E731
    before = int(git(vault_dir, "rev-list", "--count", "HEAD").stdout)
    slow = SlowCommit(monkeypatch)

    async def one(client):
        return [await send(client)]

    n = asyncio.run(probe(app, one, slow.windows))
    report(kind, n)
    (r,) = n["responses"]
    assert r.status_code in (200, 303), (r.status_code, r.text[:300])
    assert len(slow.windows) == 1 and n["loop_thread"] not in slow.threads      # committed once, on a worker thread
    assert int(git(vault_dir, "rev-list", "--count", "HEAD").stdout) == before + 1
    assert not git(vault_dir, "status", "--porcelain").stdout.strip()
    assert_responsive(n)


def test_slow_failing_commit_and_its_error_page_do_not_block_the_event_loop(settings, vault_dir, monkeypatch):
    """The error path renders a page that reads the vault; that runs off the loop as well."""
    app = create_app(settings)
    slow = SlowCommit(monkeypatch, fail=True)

    async def one(client):
        return [await client.post("/drone/demo-5in/issues/add", data={"text": "will not commit"})]

    n = asyncio.run(probe(app, one, slow.windows))
    report("failing commit", n)
    (r,) = n["responses"]
    assert r.status_code == 500 and "not committed" in r.text
    assert_responsive(n)


def test_concurrent_slow_writers_queue_on_the_vault_lock_not_on_the_loop(settings, vault_dir, monkeypatch):
    """Four writers at once: the lock runs their commits one at a time on worker threads, nothing is
    lost, and the loop keeps answering for the whole time."""
    app = create_app(settings)
    slow = SlowCommit(monkeypatch)
    sends = [WRITES["api json"], WRITES["classic form"], WRITES["tune (async route)"], WRITES["multipart upload"]]

    async def many(client):
        return await asyncio.gather(*(s(client) for s in sends))

    n = asyncio.run(probe(app, many, slow.windows))
    report("4 concurrent writers", n)
    assert [r.status_code for r in n["responses"]] == [200, 303, 200, 200]
    assert slow.max_active == 1 and len(slow.windows) == 4          # serialized by the vault lock
    assert n["elapsed"] >= 4 * SLOW and n["loop_thread"] not in slow.threads
    v = Vault(vault_dir)
    text = v.note_text("demo-5in")
    assert "slow commit" in text and "Saved tune" in text and len(v.photos("demo-5in")) == 1
    assert not git(vault_dir, "status", "--porcelain").stdout.strip()
    assert_responsive(n)
    assert n["health_during"] >= 40


def test_slow_host_script_does_not_block_the_event_loop(vault_dir, tmp_path):
    script = tmp_path / "stock.sh"
    script.write_text(f"#!/bin/sh\nsleep {SLOW}\necho rechecked\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    app = create_app(make_settings(vault_dir, tmp_path, stock_script=script))

    async def both(client):
        return [await client.post("/shopping/recheck"), await client.post("/api/shopping/recheck")]

    n = asyncio.run(probe(app, both))
    report("host script x2", n)
    classic, api = n["responses"]
    assert classic.status_code == 200 and classic.text.strip() == "rechecked"
    assert api.status_code == 200 and api.json() == {"output": "rechecked\n"}
    assert n["elapsed"] >= 2 * SLOW
    assert_responsive(n)


def test_live_server_answers_healthz_during_a_slow_git_commit(tmp_path, vault_dir):
    """No patching: a real `python -m app` on loopback, and a real git commit slowed by a pre-commit hook."""
    mark = tmp_path / "hook-started"
    hook = vault_dir / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch '{mark}'\nsleep {SLOW}\n")
    hook.chmod(0o755)
    srv = start_live(vault_dir, tmp_path)
    try:
        result: dict = {}

        def write() -> None:
            t0 = time.monotonic()
            status, _, body = raw(srv.port, "POST", "/api/drones/demo-5in/changelog",
                                  {"Content-Type": "application/json"}, json.dumps({"text": "hooked"}).encode())
            result.update(status=status, body=body, elapsed=time.monotonic() - t0, end=time.monotonic())

        t = threading.Thread(target=write)
        t.start()
        deadline = time.monotonic() + 10
        while not mark.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert mark.exists(), "the pre-commit hook never ran"
        health, fleet = [], []
        while t.is_alive():                       # the commit is in progress for all of these
            t0 = time.monotonic()
            assert raw(srv.port, "GET", "/healthz")[0] == 200
            t1 = time.monotonic()
            assert raw(srv.port, "GET", "/api/fleet")[0] == 200
            health.append((t1, t1 - t0))
            fleet.append((time.monotonic(), time.monotonic() - t1))
        t.join(timeout=30)
    finally:
        stop_live(srv)
    inside = [d for when, d in health if when < result["end"]]
    print(f"\n[event-loop] live uvicorn, git pre-commit hook sleeping {SLOW} s: POST {result['elapsed']:.3f} s | "
          f"/healthz max {max(d for _, d in health) * 1000:.1f} ms over {len(inside)} requests answered before the POST "
          f"returned | /api/fleet max {max(d for _, d in fleet) * 1000:.1f} ms")
    assert result["status"] == 200 and json.loads(result["body"])["ok"] is True
    assert result["elapsed"] >= SLOW
    assert len(inside) >= 5 and max(d for _, d in health) < BUDGET and max(d for _, d in fleet) < BUDGET
    assert "hooked" in Vault(vault_dir).note_text("demo-5in")
    assert not git(vault_dir, "status", "--porcelain").stdout.strip()
