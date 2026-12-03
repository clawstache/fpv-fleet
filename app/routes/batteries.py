"""Battery packs: list, IR readings, status, care events."""
from __future__ import annotations

from fastapi import APIRouter, Request

from ..vault import BATTERY_CHEMISTRIES, BATTERY_EVENTS, BATTERY_STATUSES, BadInput
from ..web import Fields, ctx, page, redirect, safe_next

router = APIRouter()


def _cells(data: dict) -> list[float]:
    raw = data.get("cells")
    if isinstance(raw, list):
        vals = raw
    else:
        vals = [x for x in str(raw or "").replace(",", " ").replace(";", " ").split() if x]
    try:
        return [float(x) for x in vals]
    except ValueError as e:
        raise BadInput("cell readings must be numbers (mΩ)") from e


@router.get("/batteries")
def batteries(request: Request, status: str = "", drone: str = "", q: str = ""):
    v = ctx(request).vault
    rows = v.batteries()
    if status:
        rows = [b for b in rows if b["status"] == status]
    if drone:
        rows = [b for b in rows if drone in (b.get("drones") or [])]
    if q:
        ql = q.lower()
        rows = [b for b in rows if ql in f"{b['id']} {b.get('brand') or ''} {b.get('chemistry') or ''} {b.get('notes') or ''}".lower()]
    return page(request, "batteries.html", batteries=rows, status=status, drone=drone, q=q, statuses=BATTERY_STATUSES,
                chemistries=BATTERY_CHEMISTRIES)


@router.post("/batteries")
def battery_create(request: Request, data: Fields):
    bid = ctx(request).vault.add_battery(data)
    return redirect(f"/batteries/{bid}", f"added {bid}")


@router.get("/b/{bid}")
def battery_short(bid: str):
    return redirect(f"/batteries/{bid}")


@router.get("/batteries/{bid}")
def battery(request: Request, bid: str):
    v = ctx(request).vault
    b = v.battery(bid)
    return page(request, "battery.html", b=b, statuses=BATTERY_STATUSES, chemistries=BATTERY_CHEMISTRIES, events=BATTERY_EVENTS,
                sites=v.sites(), edit=request.query_params.get("edit") == "1")


@router.post("/batteries/{bid}/ir")
def battery_ir(request: Request, bid: str, data: Fields):
    v = ctx(request).vault
    v.add_ir(bid, _cells(data))
    return redirect(f"/batteries/{bid}", "IR reading saved")


@router.post("/batteries/{bid}/status")
def battery_status(request: Request, bid: str, data: Fields):
    ctx(request).vault.set_battery_status(bid, str(data.get("status", "")))
    return redirect(f"/batteries/{bid}", f"{bid} → {data.get('status')}")


@router.post("/batteries/{bid}/event")
def battery_event(request: Request, bid: str, data: Fields):
    ctx(request).vault.add_battery_event(bid, str(data.get("event", "")))
    return redirect(safe_next(data.get("next"), f"/batteries/{bid}"), f"{bid}: {data.get('event')}")


@router.post("/batteries/{bid}/edit")
def battery_edit(request: Request, bid: str, data: Fields):
    fields = {k: data.get(k) for k in ("cells", "capacity_mah", "chemistry", "brand", "bought", "drones", "cycles", "notes") if k in data}
    ctx(request).vault.update_battery(bid, fields)
    return redirect(f"/batteries/{bid}", "saved")
