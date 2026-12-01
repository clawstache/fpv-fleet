"""Dashboard, search, login, setup, notes, QR labels, spend, shopping, roadmap pages."""
from __future__ import annotations

import io

import segno
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

from .. import bfparse, seed
from ..snapshot import usb_ports
from ..vault import BadInput, NotFound, parse_sections
from ..web import (COOKIE, Fields, _same, base_url, client_id, ctx, is_htmx, page, redirect, referer_path, safe_next,
                   session_value)

router = APIRouter()


def drone_card(c, d) -> dict:
    v = c.vault
    snaps = v.snapshots(d.key)
    dump = bfparse.parse_dump(snaps[-1].read_text()) if snaps else None
    issues = v.issues(d.key)
    open_rep = v.open_repairs(d.key)
    lint = bfparse.lint(dump, v.standard_switches()) if dump else []
    return {
        "drone": d,
        "dump": dump,
        "fc": (dump.board_name if dump and dump.board_name else d.board_name) or "?",
        "fw": f"BF {dump.version}" if dump and dump.version else "no snapshot",
        "last_snapshot": v.snapshot_time(snaps[-1]) if snaps else None,
        "snapshot_count": len(snaps),
        "issues_open": sum(1 for i in issues if not i.done),
        "repairs_open": open_rep,
        "grounded": bool(open_rep),
        "lint_red": sum(1 for i in lint if i.level == "red"),
        "lint_yellow": sum(1 for i in lint if i.level == "yellow"),
        "drift": bfparse.drift_flags(lint),
        "flight_ready": v.flight_ready(d.key),
        "bom_count": len(v.bom(d.key)["installed"]),
    }


def radio_card(c) -> dict | None:
    p = c.vault.radio_note()
    if not p:
        return None
    text = p.read_text()
    secs = parse_sections(text)
    intro = secs[0].lines[1:] if secs else text.splitlines()
    bullets = [l[2:] for l in intro if l.startswith("- ")][:4]
    backups = c.vault.radio_backups()
    return {"name": p.stem, "bullets": bullets, "backups": backups[:3], "url": f"/note/{p.stem}"}


@router.get("/")
def dashboard(request: Request):
    c = ctx(request)
    cards = [drone_card(c, d) for d in c.vault.drones()]
    orders = [p for p in c.vault.parts() if p["status"] == "ordered"]
    low_batt = [b for b in c.vault.batteries() if b["care"]]
    return page(request, "dashboard.html", cards=cards, radio=radio_card(c), usb=usb_ports(),
                orders=orders, battery_flags=low_batt, dirty=c.vault.dirty_files()[:10],
                seed_missing=seed.missing(c.vault), commits=c.vault.last_commits(6), runner=c.runner)


@router.get("/healthz")
async def healthz():
    # Touches nothing and stays on the event loop, so it answers even while every worker thread is busy.
    return {"ok": True}


# ---- search ----------------------------------------------------------------------------------

@router.get("/search")
def search(request: Request, q: str = ""):
    c = ctx(request)
    results = c.index.search(q) if q else []
    return page(request, "search.html", q=q, results=results, count=c.index.count() if q else None)


# ---- login -----------------------------------------------------------------------------------

@router.get("/login")
def login_form(request: Request, next: str = "/"):
    if not ctx(request).settings.token:
        return redirect("/")
    return page(request, "login.html", next=safe_next(next), error=None)


@router.post("/login")
def login(request: Request, data: Fields):
    c = ctx(request)
    token = c.settings.token
    nxt = safe_next(data.get("next"))
    who = client_id(request)
    if (wait := c.limiter.retry_after(who)):
        r = page(request, "login.html", 429, next=nxt, error=f"too many wrong tokens; try again in {wait} s")
        r.headers["Retry-After"] = str(wait)
        return r
    if token and _same(str(data.get("token", "")), token):
        c.limiter.success(who)
        r = redirect(nxt)
        # The cookie holds a value derived from the token (never the token), and is HTTPS-only when served over HTTPS.
        secure = request.url.scheme == "https" or (c.settings.base_url or "").lower().startswith("https://")
        r.set_cookie(COOKIE, session_value(token), max_age=365 * 86400, httponly=True, samesite="lax", secure=secure)
        return r
    if token:
        c.limiter.failure(who)
    return page(request, "login.html", 401, next=nxt, error="wrong token")


@router.post("/logout")
def logout():
    r = redirect("/login")
    r.delete_cookie(COOKIE)
    return r


# ---- setup / seed / adopt --------------------------------------------------------------------

@router.get("/setup")
def setup(request: Request):
    c = ctx(request)
    return page(request, "setup.html", missing=seed.missing(c.vault), dirty=c.vault.dirty_files(),
                is_git=c.vault.is_git, tool_ok=c.runner.tool_ok, errors=c.vault.validate_parts(),
                parts_count=len(c.vault.parts()), has_fleet=c.vault.has_fleet, runner=c.runner)


@router.post("/setup/seed")
def setup_seed(request: Request):
    created = seed.apply(ctx(request).vault)
    return redirect("/setup", f"seeded {', '.join(created) if created else 'nothing (all present)'}")


@router.post("/vault/adopt")
def adopt(request: Request, data: Fields):
    rel = str(data.get("file", "")).strip()
    if not rel or rel.startswith("/") or ".." in rel:
        raise BadInput("bad file")
    c = ctx(request)
    ok = c.vault.adopt(rel)   # one file inside the vault; never ".", a directory or .git
    back = safe_next(data.get("next"), "") or referer_path(request)
    return redirect(back, f"committed pending changes to {rel}" if ok else f"nothing to commit for {rel}")


# ---- generic note ----------------------------------------------------------------------------

@router.get("/note/{stem}")
def note(request: Request, stem: str):
    c = ctx(request)
    p = c.vault.note_by_stem(stem)
    if not p:
        raise NotFound(f"note {stem!r} not found")
    for d in c.vault.drones():
        if d.note == p.name:
            return redirect(f"/drone/{d.key}")
    return page(request, "note.html", title=p.stem, text=p.read_text(), rel=p.name)


# ---- QR labels -------------------------------------------------------------------------------

def _qr_items(c, base: str) -> list[dict]:
    items = []
    for d in c.vault.drones():
        items.append({"kind": "drone", "id": d.key, "label": d.name, "sub": d.board_name, "url": f"{base}/drone/{d.key}"})
    for b in c.vault.batteries():
        if b["status"] != "retired":
            items.append({"kind": "battery", "id": b["id"], "label": b["id"], "sub": f"{b.get('cells')}S {b.get('capacity_mah')} mAh", "url": f"{base}/b/{b['id']}"})
    for p in c.vault.parts():
        if p["status"] == "in_stock":
            items.append({"kind": "part", "id": p["id"], "label": p["name"], "sub": p.get("category", ""), "url": f"{base}/parts/{p['id']}"})
    return items


@router.get("/qr")
def qr_sheet(request: Request, kind: str = ""):
    c = ctx(request)
    items = _qr_items(c, base_url(request))
    if kind:
        items = [i for i in items if i["kind"] == kind]
    return page(request, "qr.html", items=items, kind=kind, base=base_url(request))


@router.get("/qr/{kind}/{ident}.svg")
def qr_svg(request: Request, kind: str, ident: str):
    base = base_url(request)
    if kind == "drone":
        url = f"{base}/drone/{ident}"
    elif kind == "battery":
        url = f"{base}/b/{ident}"
    elif kind == "part":
        url = f"{base}/parts/{ident}"
    else:
        raise NotFound("bad kind")
    if request.query_params.get('unified') == '1':
        from urllib.parse import quote
        area = {'drone': 'drone', 'battery': 'batteries', 'part': 'parts'}[kind]
        url = f'{base}/#/{area}/{quote(ident, safe="")}'
    # Standalone <img> SVGs need xmlns; svg_inline() omits it and browsers then show nothing.
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=4, dark="#000", light="#fff",
                                    xmldecl=False, svgns=True, border=2)
    return Response(buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "no-cache"})


# ---- spend / shopping ------------------------------------------------------------------------

@router.get("/spend")
def spend(request: Request):
    c = ctx(request)
    s = c.vault.spend()
    repairs = {r.id: r for r in c.vault.repairs()}
    return page(request, "spend.html", spend=s, repairs=repairs,
                total_spent=sum(x["spent"] for x in s["by_drone"].values()),
                total_planned=sum(x["planned"] for x in s["by_drone"].values()))


@router.get("/shopping")
def shopping(request: Request):
    c = ctx(request)
    parts = [p for p in c.vault.parts() if p["status"] in ("wishlist", "ordered")]
    groups: dict[str, list] = {}
    for p in parts:
        key = p.get("for_drone") or p.get("drone") or "general"
        groups.setdefault(key, []).append(p)
    totals = {k: sum(p["total"] or 0 for p in v) for k, v in groups.items()}
    by_repair: dict[str, list] = {}
    for p in parts:
        if p.get("repair"):
            by_repair.setdefault(str(p["repair"]), []).append(p)
    return page(request, "shopping.html", groups=groups, totals=totals, by_repair=by_repair,
                grand=sum(totals.values()), ordered=[p for p in parts if p["status"] == "ordered"],
                stock_script=c.settings.stock_script)


@router.post("/shopping/recheck")
def shopping_recheck(request: Request):
    """Optional host script — off unless FLEET_STOCK_SCRIPT is set; never automatic."""
    import subprocess

    c = ctx(request)
    if not c.settings.stock_script:
        raise BadInput("FLEET_STOCK_SCRIPT is not set — stock re-check is disabled")
    try:
        r = subprocess.run([str(c.settings.stock_script)], capture_output=True, text=True, timeout=120)
        out = (r.stdout + r.stderr)[-4000:]
    except (OSError, subprocess.TimeoutExpired) as e:
        out = f"failed: {e}"
    return PlainTextResponse(out)


# ---- roadmap (ideas that are not built; kept as plain pages so links and the API stay stable) ----

PHASE2 = {
    "firmware": ("Firmware tracker", "Current vs latest Betaflight / AM32 / ELRS / EdgeTX versions. Would need an opt-in network fetch."),
    "notifications": ("Notifications", "Outgoing webhook: pack storage reminders, part ETA, stale open repairs."),
    "blackbox": ("Blackbox analysis", "Upload + summary via `blackbox_decode` if present on the host; EdgeTX log import; GPS track map."),
}


@router.get("/phase2/{name}")
def phase2(request: Request, name: str):
    if name not in PHASE2:
        raise NotFound("unknown")
    title, desc = PHASE2[name]
    return page(request, "phase2.html", 200, title=title, desc=desc, items=PHASE2)
