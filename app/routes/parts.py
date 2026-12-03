"""Parts inventory, orders, BOM moves, component settings, and each part's reference docs panel."""
from __future__ import annotations

from fastapi import APIRouter, Request

from ..vault import PART_CATEGORIES, PART_STATUSES, BadInput
from ..web import Fields, ctx, page, redirect, safe_next
from .docs import docs_view

router = APIRouter()
EDITABLE = ["name", "category", "qty", "status", "drone", "for_drone", "repair", "vendor", "url", "price", "ordered", "eta", "tracking", "notes"]


@router.get("/parts")
def parts(request: Request, status: str = "", category: str = "", drone: str = "", q: str = ""):
    v = ctx(request).vault
    rows = v.parts()
    if status:
        rows = [p for p in rows if p["status"] == status]
    if category:
        rows = [p for p in rows if p["category"] == category]
    if drone:
        rows = [p for p in rows if p.get("any_drone") == drone] if drone != "spares" else [p for p in rows if not p.get("any_drone")]
    if q:
        ql = q.lower()
        rows = [p for p in rows if ql in (p["name"] + " " + str(p.get("notes", "")) + " " + p["id"]).lower()]
    return page(request, "parts.html", parts=rows, status=status, category=category, drone=drone, q=q,
                statuses=PART_STATUSES, categories=PART_CATEGORIES, errors=v.validate_parts())


@router.get("/parts/new")
def part_new(request: Request, drone: str = "", repair: str = "", status: str = "wishlist"):
    return page(request, "part_form.html", p=None, drone=drone, repair=repair, status=status,
                statuses=PART_STATUSES, categories=PART_CATEGORIES, repairs=ctx(request).vault.repairs())


@router.post("/parts")
def part_create(request: Request, data: Fields):
    pid = ctx(request).vault.add_part(data)
    return redirect(f"/parts/{pid}", f"added {pid}")


@router.get("/parts/{pid}")
def part(request: Request, pid: str):
    v = ctx(request).vault
    p = v.part(pid)
    repair = None
    if p.get("repair"):
        try:
            repair = v.repair(str(p["repair"]))
        except Exception:  # noqa: BLE001 — dangling repair reference is user data
            repair = None
    if request.query_params.get("edit") == "1":
        return page(request, "part_form.html", p=p, drone=p.get("drone", ""), repair=p.get("repair", ""), status=p["status"],
                    statuses=PART_STATUSES, categories=PART_CATEGORIES, repairs=v.repairs())
    return page(request, "part.html", p=p, statuses=PART_STATUSES, categories=PART_CATEGORIES, repair=repair, repairs=v.repairs(),
                docs=docs_view(v, "parts", pid, request.query_params.get("doc_type", "")))


@router.post("/parts/{pid}")
def part_update(request: Request, pid: str, data: Fields):
    fields = {k: data.get(k) for k in EDITABLE if k in data}
    ctx(request).vault.update_part(pid, fields)
    return redirect(f"/parts/{pid}", "saved")


@router.post("/parts/{pid}/receive")
def part_receive(request: Request, pid: str, data: Fields):
    ctx(request).vault.receive_part(pid)
    return redirect(safe_next(data.get("next"), f"/parts/{pid}"), f"{pid} received → in_stock")


@router.post("/parts/{pid}/install")
def part_install(request: Request, pid: str, data: Fields):
    drone = str(data.get("drone", "")).strip()
    if not drone:
        raise BadInput("choose a drone")
    ctx(request).vault.install_part(pid, drone, str(data.get("note") or ""))
    return redirect(safe_next(data.get("next"), f"/parts/{pid}"), f"{pid} installed on {drone} (changelog updated)")


@router.post("/parts/{pid}/move")
def part_move(request: Request, pid: str, data: Fields):
    ctx(request).vault.move_part(pid, str(data.get("to", "")).strip(), str(data.get("note") or ""))
    return redirect(safe_next(data.get("next"), f"/parts/{pid}"), f"{pid} moved")


@router.post("/parts/{pid}/components")
def part_components(request: Request, pid: str, data: Fields):
    comp = {k[5:]: str(val).strip() for k, val in data.items() if k.startswith("comp_")}
    if data.get("new_key"):
        comp[str(data["new_key"]).strip()] = str(data.get("new_value", "")).strip()
    ctx(request).vault.set_component_settings(pid, comp)
    return redirect(f"/parts/{pid}", "component settings saved")
