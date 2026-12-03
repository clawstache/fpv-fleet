"""Repair tickets."""
from __future__ import annotations

import re

from fastapi import APIRouter, Request

from ..vault import REPAIR_STATUSES, BadInput
from ..web import Fields, ctx, fragment, is_htmx, page, redirect

router = APIRouter()
# A photo tied to a ticket is recorded as a log line: photo `photos/<drone>/<file>` — caption
PHOTO_LINE_RE = re.compile(r"photo `photos/([A-Za-z0-9][A-Za-z0-9._-]*)/([^`/\\]+)`(?: — ([^\n]*))?")


@router.get("/repairs")
def repairs(request: Request, status: str = "", drone: str = "", q: str = ""):
    v = ctx(request).vault
    rows = v.repairs(status or None, drone or None)
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in f"{r.id} {r.title} {r.drone} {r.body}".lower()]
    return page(request, "repairs.html", repairs=rows, status=status, drone=drone, q=q, statuses=REPAIR_STATUSES)


@router.get("/repairs/new")
def repair_new(request: Request, drone: str = "", title: str = "", flight: str = "", symptoms: str = ""):
    v = ctx(request).vault
    return page(request, "repair_new.html", drone=drone, title=title, flight=flight, symptoms=symptoms,
                statuses=REPAIR_STATUSES, parts=[p for p in v.parts() if p["status"] in ("wishlist", "ordered", "in_stock", "damaged")])


@router.post("/repairs")
def repair_create(request: Request, data: Fields):
    v = ctx(request).vault
    parts = data.get("parts") or []
    if isinstance(parts, str):
        parts = [p.strip() for p in parts.split(",") if p.strip()]
    log = str(data.get("log") or "")
    if data.get("flight"):
        log = (log + " " if log else "") + f"opened from flight `{data['flight']}`"
    rid = v.new_repair(str(data.get("drone", "")), str(data.get("title", "")), str(data.get("status") or "open"),
                       parts, str(data.get("symptoms") or ""), log=log)
    return redirect(f"/repairs/{rid}", f"opened {rid}")


@router.get("/repairs/{rid}")
def repair(request: Request, rid: str):
    v = ctx(request).vault
    r = v.repair(rid)
    parts = {p["id"]: p for p in v.parts()}
    linked = [parts.get(p, {"id": p, "name": p, "status": "?"}) for p in r.parts]
    related = [p for p in v.parts() if p.get("repair") == rid and p["id"] not in r.parts]
    photos = [{"drone": m.group(1), "name": m.group(2), "caption": (m.group(3) or "").strip()}
              for m in PHOTO_LINE_RE.finditer(r.body)]
    return page(request, "repair.html", r=r, linked=linked, related=related, statuses=REPAIR_STATUSES,
                all_parts=sorted(v.parts(), key=lambda p: p["name"].lower()), photos=photos,
                total=sum((p.get("total") or 0) for p in linked + related if isinstance(p, dict)))


@router.post("/repairs/{rid}/status")
def repair_status(request: Request, rid: str, data: Fields):
    v = ctx(request).vault
    v.set_repair_status(rid, str(data.get("status", "")))
    return redirect(f"/repairs/{rid}", f"{rid} → {data.get('status')}")


@router.post("/repairs/{rid}/log")
def repair_log(request: Request, rid: str, data: Fields):
    v = ctx(request).vault
    v.append_repair_log(rid, str(data.get("text", "")))
    if is_htmx(request):
        return fragment(request, "_repair_log.html", r=v.repair(rid))
    return redirect(f"/repairs/{rid}")


@router.post("/repairs/{rid}/measure")
def repair_measure(request: Request, rid: str, data: Fields):
    v = ctx(request).vault
    v.add_measurement(rid, str(data.get("label", "")), str(data.get("value", "")), str(data.get("unit", "")))
    if is_htmx(request):
        return fragment(request, "_repair_log.html", r=v.repair(rid))
    return redirect(f"/repairs/{rid}")


@router.post("/repairs/{rid}/parts")
def repair_parts(request: Request, rid: str, data: Fields):
    v = ctx(request).vault
    pid = str(data.get("part", "")).strip()
    if not pid:
        raise BadInput("choose a part")
    v.link_repair_part(rid, pid, unlink=bool(data.get("unlink")))
    return redirect(f"/repairs/{rid}")


@router.post("/repairs/{rid}/title")
def repair_title(request: Request, rid: str, data: Fields):
    ctx(request).vault.set_repair_title(rid, str(data.get("title", "")))
    return redirect(f"/repairs/{rid}")
