"""Drone page: overview, config (snapshots/diff/lint/ports/remap), issues, changelog, BOM,
batteries, flights, checklists, files & photos, reference docs, saved tuning sessions."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from starlette.datastructures import UploadFile

from .. import bfparse, tunes
from ..vault import BadInput, NotFound, parse_ports_section, parse_sections
from ..vault import PHOTO_EXT, UPLOAD_MAX_BYTES
from ..web import Fields, Multipart, ctx, fragment, is_htmx, page, redirect, safe_next, user_file_response
from .docs import docs_view

router = APIRouter()
TABS = ["overview", "config", "issues", "changelog", "repairs", "parts", "batteries", "flights", "checklists", "files",
        "docs", "tunes"]


def _common(c, key: str) -> dict:
    v = c.vault
    d = v.drone(key)
    snaps = v.snapshots(key)
    dump = bfparse.parse_dump(snaps[-1].read_text()) if snaps else None
    lint = bfparse.lint(dump, v.standard_switches()) if dump else []
    return {
        "d": d, "key": key, "snaps": [{"path": p, "name": p.name, "time": v.snapshot_time(p)} for p in reversed(snaps)],
        "dump": dump, "lint": lint, "drift": bfparse.drift_flags(lint),
        "issues": v.issues(key), "open_repairs": v.open_repairs(key), "flight_ready": v.flight_ready(key),
        "note_text": v.note_text(key), "dirty": v.dirty_status(d.note).strip(),
    }


def overview_md(text: str) -> str:
    # Sections can nest under the note title; exclude their line spans once.
    omitted = {i for s in parse_sections(text) if s.title.strip().lower() in ('open issues', 'changelog')
               for i in range(s.start, s.end)}
    return '\n'.join(line for i, line in enumerate(text.split('\n')) if i not in omitted)


@router.get("/drone/{key}")
def drone_page(request: Request, key: str, tab: str = "overview"):
    c = ctx(request)
    v = c.vault
    if tab not in TABS:
        tab = "overview"
    k = _common(c, key)
    extra: dict = {}
    text = k["note_text"]
    if tab == "overview":
        # whole note minus Open issues / Changelog (they have their own tabs)
        extra["overview_md"] = overview_md(text)
        extra["docs"] = docs_view(v, "drones", key, request.query_params.get("doc_type", ""))
        extra["sessions"] = tunes.saved_sessions(v, key)
        extra["bom"] = v.bom(key)
        extra["components"] = [p for p in v.parts() if p.get("drone") == key and p.get("components")]
        extra["ports"] = bfparse.port_map(k["dump"], parse_ports_section(text)) if k["dump"] else [
            {"port": p, "functions": [], "mask": None, "note": n, "verified": True, "bauds": ""} for p, n in parse_ports_section(text).items()]
    elif tab == "config":
        extra["key_settings"] = bfparse.key_settings(k["dump"]) if k["dump"] else []
        extra["ports"] = bfparse.port_map(k["dump"], parse_ports_section(text)) if k["dump"] else []
        extra["rateprofiles"] = k["dump"].rateprofile_summary() if k["dump"] else []
        extra["raw_values"] = _raw_values(k["dump"]) if k["dump"] else []
        extra["components"] = [p for p in v.parts() if p.get("drone") == key and p.get("components")]
        a = request.query_params.get("a")
        b = request.query_params.get("b")
        names = [s["name"] for s in k["snaps"]]
        if not a and len(names) >= 2:
            a, b = names[1], names[0]
        extra["diff_a"], extra["diff_b"] = a, b
        if a and b and a in names and b in names:
            extra["diff"] = bfparse.diff_rows(v.snapshot_path(key, a).read_text(), v.snapshot_path(key, b).read_text())
    elif tab == "changelog":
        extra["changelog"] = v.changelog(key)
    elif tab == "repairs":
        extra["repairs"] = v.repairs(drone=key)
    elif tab == "parts":
        extra["bom"] = v.bom(key)
        extra["all_parts"] = v.parts()
    elif tab == "batteries":
        extra["batteries"] = [b for b in v.batteries() if key in (b.get("drones") or [])]
    elif tab == "flights":
        extra["flights"] = v.flights(key)
    elif tab == "checklists":
        extra["checklist"] = v.checklist(key)
    elif tab == "files":
        extra["files"] = v.drone_files(key)
        extra["photos"] = v.photos(key)
        extra["captions"] = _captions(v, key)
        extra["repairs"] = sorted(v.repairs(drone=key), key=lambda r: not r.is_open)   # open tickets first
    elif tab == "docs":
        extra["docs"] = docs_view(v, "drones", key, request.query_params.get("doc_type", ""))
        extra["own_parts"] = [p for p in v.parts() if p.get("any_drone") == key]
    elif tab == "tunes":
        extra["sessions"] = tunes.saved_sessions(v, key)
    return page(request, "drone.html", tab=tab, tabs=TABS, **k, **extra)


def _raw_values(dump) -> list[dict]:
    """Every value the latest dump sets, grouped the way Betaflight scopes them: master settings,
    then each PID profile and each rate profile. This is where the PID gains and filter settings are."""
    groups = [{"title": "Master", "rows": sorted(dump.master.items())}]
    groups += [{"title": f"PID profile {i}", "rows": sorted(vals.items())} for i, vals in sorted(dump.profiles.items())]
    groups += [{"title": f"Rate profile {i}", "rows": sorted(vals.items())} for i, vals in sorted(dump.rateprofiles.items())]
    return [g for g in groups if g["rows"]]


def _captions(v, key: str) -> dict:
    """Photo captions, or none when the captions file was edited into something else."""
    try:
        c = v.photo_captions(key)
    except ValueError:
        return {}
    return c if isinstance(c, dict) else {}


# ---- saved tuning sessions (read-only) -----------------------------------------------------------

@router.get("/drone/{key}/tunes/{name}")
def tune_session(request: Request, key: str, name: str):
    c = ctx(request)
    d = c.vault.drone(key)
    s = tunes.load_session(c.vault, key, name)

    def listed(field: str) -> list:
        val = s.get(field)
        return val if isinstance(val, list) else []
    notes, checks = listed("notes"), listed("checks")
    stages = [{"n": i + 1, "note": str(notes[i] or "") if i < len(notes) else "",
               "checks": checks[i] if i < len(checks) and isinstance(checks[i], list) else []}
              for i in range(max(len(notes), len(checks)))]
    return page(request, "tune.html", d=d, key=key, file=name, s=s, stages=stages,
                tests=[t for t in listed("tests") if isinstance(t, dict)])


# ---- config ----------------------------------------------------------------------------------

@router.get("/drone/{key}/config/{name}")
def raw_dump(request: Request, key: str, name: str, download: int = 0):
    p = ctx(request).vault.snapshot_path(key, name)
    headers = {"Content-Disposition": f'attachment; filename="{key}_{name}"'} if download else {}
    return PlainTextResponse(p.read_text(), headers=headers)


@router.get("/drone/{key}/diff")
def diff(request: Request, key: str, a: str, b: str):
    v = ctx(request).vault
    rows = bfparse.diff_rows(v.snapshot_path(key, a).read_text(), v.snapshot_path(key, b).read_text())
    return fragment(request, "_diff.html", rows=rows, a=a, b=b, key=key)


@router.get("/drone/{key}/remap")
def remap_form(request: Request, key: str):
    c = ctx(request)
    k = _common(c, key)
    return page(request, "remap.html", **k, result=None, form={"target_board": "", "uarts": "UART1,UART2,UART3,UART4,UART5,UART6", "rx": "", "msp": "", "gps": "", "esc": "", "blackbox": "", "vtx": "", "telemetry": "", "snap": k["snaps"][0]["name"] if k["snaps"] else ""})


@router.post("/drone/{key}/remap")
def remap_run(request: Request, key: str, data: Fields):
    c = ctx(request)
    k = _common(c, key)
    snap = str(data.get("snap") or "")
    text = c.vault.snapshot_path(key, snap).read_text()
    uarts = [u.strip().upper() for u in str(data.get("uarts", "")).replace(";", ",").split(",") if u.strip()]
    assign = {g: str(data.get(g)).strip().upper() for g in bfparse.FUNCTION_GROUPS if data.get(g)}
    res = bfparse.remap(text, str(data.get("target_board") or "NEWBOARD").strip(), uarts, assign)
    if data.get("download"):
        return PlainTextResponse(res.text, headers={"Content-Disposition": f'attachment; filename="{key}_remap_{snap}"'})
    return page(request, "remap.html", **k, result=res, form=data)


# ---- issues / changelog (surgical edits) -------------------------------------------------------

@router.post("/drone/{key}/issues/toggle")
def issue_toggle(request: Request, key: str, data: Fields):
    v = ctx(request).vault
    v.toggle_issue(key, int(data.get("index", -1)))
    if is_htmx(request):
        return fragment(request, "_issues.html", key=key, issues=v.issues(key))
    return redirect(f"/drone/{key}?tab=issues")


@router.post("/drone/{key}/issues/add")
def issue_add(request: Request, key: str, data: Fields):
    v = ctx(request).vault
    v.add_issue(key, str(data.get("text", "")))
    if is_htmx(request):
        return fragment(request, "_issues.html", key=key, issues=v.issues(key))
    return redirect(f"/drone/{key}?tab=issues")


@router.post("/drone/{key}/changelog")
def changelog_add(request: Request, key: str, data: Fields):
    v = ctx(request).vault
    text = str(data.get("text", "")).strip()
    if not text:
        raise BadInput("empty changelog text")
    v.add_changelog(key, text)
    if is_htmx(request):
        return fragment(request, "_changelog.html", key=key, changelog=v.changelog(key))
    return redirect(f"/drone/{key}?tab=changelog")


# ---- checklists ------------------------------------------------------------------------------

@router.post("/drone/{key}/checklist/toggle")
def checklist_toggle(request: Request, key: str, data: Fields):
    v = ctx(request).vault
    v.toggle_checklist(key, str(data.get("which", "")), int(data.get("index", -1)))
    if is_htmx(request):
        return fragment(request, "_checklist.html", key=key, checklist=v.checklist(key))
    return redirect(f"/drone/{key}?tab=checklists")


@router.post("/drone/{key}/checklist/add")
def checklist_add(request: Request, key: str, data: Fields):
    v = ctx(request).vault
    v.add_checklist_item(key, str(data.get("which", "")), str(data.get("text", "")))
    if is_htmx(request):
        return fragment(request, "_checklist.html", key=key, checklist=v.checklist(key))
    return redirect(f"/drone/{key}?tab=checklists")


@router.post("/drone/{key}/checklist/reset")
def checklist_reset(request: Request, key: str):
    v = ctx(request).vault
    v.reset_preflight(key)
    if is_htmx(request):
        return fragment(request, "_checklist.html", key=key, checklist=v.checklist(key))
    return redirect(f"/drone/{key}?tab=checklists")


# ---- files & photos ---------------------------------------------------------------------------

@router.get("/drone/{key}/files/{idx}")
def drone_file(request: Request, key: str, idx: int, name: str = ""):
    files = ctx(request).vault.drone_files(key)
    if idx < 0 or idx >= len(files):
        raise NotFound("file not found")
    p = Path(files[idx]["path"])
    if p.is_dir() and name:
        q = (p / Path(name).name)
        if Path(name).name == name and q.is_file() and q.resolve().parent == p.resolve():
            return user_file_response(q)
        raise NotFound("file not found")
    if p.is_file():
        return user_file_response(p)
    raise NotFound("not a file")


@router.post("/drone/{key}/photos")
def photo_upload(request: Request, key: str, f: Multipart):
    up = f.get("photo")
    if not isinstance(up, UploadFile) or not up.filename:
        raise BadInput("choose a photo")
    if Path(up.filename).suffix.lower() not in PHOTO_EXT:
        raise BadInput("choose a raster image (jpg, png, gif, webp or avif)")
    data = up.file.read(UPLOAD_MAX_BYTES + 1)
    if len(data) > UPLOAD_MAX_BYTES:
        raise BadInput("photo larger than 25 MB")
    rel = ctx(request).vault.add_photo(key, up.filename, data, str(f.get("repair") or "") or None, str(f.get("caption") or ""))
    return redirect(safe_next(f.get("next"), f"/drone/{key}?tab=files"), f"saved {rel}")


@router.get("/photos/{key}/{name}")
def photo(request: Request, key: str, name: str):
    return user_file_response(ctx(request).vault.photo_file(key, name))


# ---- component settings on a part from the drone page -------------------------------------------

@router.post("/drone/{key}/components/{pid}")
def components(request: Request, key: str, pid: str, data: Fields):
    v = ctx(request).vault
    comp = {k[5:]: str(val).strip() for k, val in data.items() if k.startswith("comp_")}
    if data.get("new_key") and data.get("new_value"):
        comp[str(data["new_key"]).strip()] = str(data["new_value"]).strip()
    v.set_component_settings(pid, comp)
    return redirect(f"/parts/{pid}", "component settings saved")
