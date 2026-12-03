"""Quick flight log (phone-first) and flying sites."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request
from starlette.datastructures import UploadFile

from ..vault import FLIGHT_ATTACH_EXT, FLIGHT_OUTCOMES, UPLOAD_MAX_BYTES, BadInput
from ..web import Fields, Multipart, ctx, page, redirect, user_file_response

router = APIRouter()


@router.get("/flights")
def flights(request: Request, drone: str = "", q: str = ""):
    v = ctx(request).vault
    rows = v.flights(drone or None)
    if q:
        ql = q.lower()
        rows = [f for f in rows if ql in " ".join(str(f.get(k) or "") for k in ("date", "drone", "battery", "site", "outcome", "notes", "dir")).lower()]
    return page(request, "flights.html", flights=rows, drone=drone, q=q)


@router.get("/flights/new")
def flight_new(request: Request, drone: str = "", battery: str = ""):
    v = ctx(request).vault
    return page(request, "flight_new.html", drone=drone, battery=battery, outcomes=FLIGHT_OUTCOMES,
                batteries=[b for b in v.batteries() if b["status"] in ("active", "storage")], sites=v.sites())


@router.post("/flights")
def flight_create(request: Request, f: Multipart):
    data = {k: f.get(k) for k in f.keys() if not isinstance(f.get(k), UploadFile)}
    attachments: dict[str, bytes] = {}
    for key in ("blackbox", "edgetx_log"):
        up = f.get(key)
        if isinstance(up, UploadFile) and up.filename:
            if Path(up.filename).suffix.lower() not in FLIGHT_ATTACH_EXT[key]:
                raise BadInput("unsupported log file type")
            blob = up.file.read(UPLOAD_MAX_BYTES + 1)
            if len(blob) > UPLOAD_MAX_BYTES:
                raise BadInput("attachment larger than 25 MB")
            attachments[up.filename] = blob
    notes = str(data.get("notes") or "")
    if data.get("dvr"):
        notes = (notes + "\n" if notes else "") + f"DVR: {data['dvr']}"
    try:
        minutes = float(str(data.get("minutes") or "0") or 0)
    except ValueError as e:
        raise BadInput("minutes must be a number") from e
    v = ctx(request).vault
    res = v.add_flight(str(data.get("drone", "")), str(data.get("battery") or "") or None, int(minutes * 60),
                       str(data.get("site") or "") or None, str(data.get("outcome", "ok")), notes, attachments=attachments or None)
    if res["outcome"] != "ok":
        title = quote(f"{res['outcome']} on {res['date'][:10]}" + (f" at {res['site']}" if res["site"] else ""))
        return redirect(f"/flights/{res['drone']}/{res['dir']}", f"logged — outcome {res['outcome']}: open a repair ticket?")
    return redirect(f"/flights/{res['drone']}/{res['dir']}", "flight logged" + (f"; {res['battery']} cycles +1" if res["battery"] else ""))


@router.get("/flights/{drone}/{dirname}")
def flight(request: Request, drone: str, dirname: str):
    v = ctx(request).vault
    f = v.flight(drone, dirname)
    repair_url = None
    if f.get("outcome") != "ok":
        repair_url = (f"/repairs/new?drone={drone}&title=" + quote(f"{f.get('outcome')} on {str(f.get('date', ''))[:10]}" + (f" at {f['site']}" if f.get("site") else ""))
                      + "&flight=" + quote(f["rel"]) + "&symptoms=" + quote(str(f.get("notes") or "")))
    has_blackbox = any(str(n).lower().endswith((".bbl", ".bfl")) for n in f.get("files") or [])
    return page(request, "flight.html", f=f, repair_url=repair_url, has_blackbox=has_blackbox)


@router.get("/flights/{drone}/{dirname}/{name}")
def flight_file(request: Request, drone: str, dirname: str, name: str):
    return user_file_response(ctx(request).vault.flight_file(drone, dirname, name))


# ---- sites ------------------------------------------------------------------------------------

@router.get("/sites")
def sites(request: Request):
    return page(request, "sites.html", sites=ctx(request).vault.sites(), edit=request.query_params.get("edit"))


@router.post("/sites")
def site_create(request: Request, data: Fields):
    sid = ctx(request).vault.add_site(data)
    return redirect("/sites", f"added {sid}")


@router.post("/sites/{sid}")
def site_update(request: Request, sid: str, data: Fields):
    fields = {k: data.get(k) for k in ("name", "lat", "lon", "rules", "permit", "notes", "last_flown") if k in data}
    ctx(request).vault.update_site(sid, fields)
    return redirect("/sites", "saved")
