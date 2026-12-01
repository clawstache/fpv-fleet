"""JSON API for scripts, the MCP server and the optional SPA: mirrors every write action; same token
(Bearer / X-Fleet-Token / login cookie)."""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from .. import seed, render
from ..vault import add_changelog_text, parse_ports_section
from ..web import base_url
from .drones import overview_md
from .dashboard import _qr_items, radio_card, shopping_recheck, PHASE2
from ..tunes import parse_session

from .. import bfparse
from ..snapshot import usb_ports
from ..vault import (DOC_MAX_BYTES, DOC_TYPES, FLIGHT_ATTACH_EXT, PHOTO_EXT, UPLOAD_MAX_BYTES, BadInput, NotFound,
                     plain)
from ..web import Fields, Multipart, ctx, user_file_response
from .snapshot import start_job

router = APIRouter(prefix="/api")


def _dump_json(d: bfparse.Dump | None) -> dict | None:
    if not d:
        return None
    return {
        "board": d.board_name, "version": d.version, "mcu": d.mcu, "craft_name": d.craft_name,
        "failsafe_procedure": d.failsafe_procedure, "features": d.features, "beacons": d.beacons,
        "aux": [{"aux": a.aux, "mode": a.mode_name, "mode_id": a.mode_id, "low": a.low, "high": a.high, "raw": a.raw} for a in d.aux],
        "serial": [{"port": s.port, "mask": s.mask, "functions": s.functions, "raw": s.raw} for s in d.serial],
        "rateprofiles": d.rateprofile_summary(),
    }


# ---- read -------------------------------------------------------------------------------------

@router.get("/fleet")
def fleet(request: Request):
    c = ctx(request)
    v = c.vault
    out = []
    for d in v.drones():
        snaps = v.snapshots(d.key)
        dump = bfparse.parse_dump(snaps[-1].read_text()) if snaps else None
        open_rep = v.open_repairs(d.key)
        out.append({
            "key": d.key, "name": d.name, "board_name": d.board_name, "note": d.note,
            "fc": dump.board_name if dump else d.board_name, "firmware": dump.version if dump else None,
            "last_snapshot": snaps[-1].name if snaps else None,
            "open_issues": [i.text for i in v.issues(d.key) if not i.done],
            "open_repairs": [{"id": r.id, "status": r.status, "title": r.title} for r in open_rep],
            "grounded": bool(open_rep), "flight_ready": v.flight_ready(d.key),
        })
    return {"drones": out, "usb": usb_ports()}


@router.get("/drones/{key}")
def drone(request: Request, key: str):
    v = ctx(request).vault
    d = v.drone(key)
    dump = v.latest_dump(key)
    lint = bfparse.lint(dump, v.standard_switches()) if dump else []
    return {
        "key": d.key, "name": d.name, "config": _dump_json(dump),
        "lint": [{"level": i.level, "check": i.check, "detail": i.detail, "raw": i.raw} for i in lint],
        "issues": [{"index": i.index, "done": i.done, "text": i.text} for i in v.issues(key)],
        "changelog": [{"date": e.date, "text": e.text, "sub": e.sub} for e in v.changelog(key)[:50]],
        "bom": {k: [p["id"] for p in ps] for k, ps in v.bom(key).items()},
        "repairs": [{"id": r.id, "status": r.status, "title": r.title} for r in v.repairs(drone=key)],
        "checklist": v.checklist(key),
    }


@router.get("/lint/{key}")
def lint(request: Request, key: str):
    v = ctx(request).vault
    dump = v.latest_dump(key)
    if not dump:
        raise NotFound("no snapshot")
    return [{"level": i.level, "check": i.check, "detail": i.detail, "raw": i.raw} for i in bfparse.lint(dump, v.standard_switches())]


@router.get("/search")
def search(request: Request, q: str = ""):
    return ctx(request).index.search(q)


@router.get("/parts")
def parts(request: Request, status: str = "", drone: str = ""):
    rows = ctx(request).vault.parts()
    if status:
        rows = [p for p in rows if p["status"] == status]
    if drone:
        rows = [p for p in rows if p.get("any_drone") == drone]
    return rows


@router.get("/batteries")
def batteries(request: Request):
    return ctx(request).vault.batteries()


@router.get("/repairs")
def repairs(request: Request, status: str = "", drone: str = ""):
    return [{"id": r.id, "drone": r.drone, "title": r.title, "status": r.status, "opened": plain(r.meta.get("opened")),
             "parts": r.parts} for r in ctx(request).vault.repairs(status or None, drone or None)]


@router.get("/repairs/{rid}")
def repair(request: Request, rid: str):
    r = ctx(request).vault.repair(rid)
    return {'id': r.id, 'meta': plain(r.meta), 'body': r.body,
            'log': [{'date': e.date, 'text': e.text} for e in r.log_entries()],
            'html': render.render_markdown(r.body, ctx(request).vault.wikilink_targets())}


@router.get("/flights")
def flights(request: Request, drone: str = ""):
    return ctx(request).vault.flights(drone or None)


@router.get("/sites")
def sites(request: Request):
    return ctx(request).vault.sites()


# ---- write ------------------------------------------------------------------------------------

@router.post("/repairs")
def repair_create(request: Request, d: Fields):
    v = ctx(request).vault
    parts = d.get("parts") or []
    if isinstance(parts, str):
        parts = [p.strip() for p in parts.split(",") if p.strip()]
    rid = v.new_repair(str(d.get("drone", "")), str(d.get("title", "")), str(d.get("status") or "open"), parts,
                       str(d.get("symptoms") or ""), log=str(d.get("log") or ""))
    return {"ok": True, "id": rid, "url": f"/repairs/{rid}"}


@router.post("/repairs/{rid}/log")
def repair_log(request: Request, rid: str, d: Fields):
    ctx(request).vault.append_repair_log(rid, str(d.get("text", "")))
    return {"ok": True, "id": rid}


@router.post("/repairs/{rid}/status")
def repair_status(request: Request, rid: str, d: Fields):
    ctx(request).vault.set_repair_status(rid, str(d.get("status", "")))
    return {"ok": True, "id": rid, "status": d.get("status")}


@router.post("/repairs/{rid}/measure")
def repair_measure(request: Request, rid: str, d: Fields):
    ctx(request).vault.add_measurement(rid, str(d.get("label", "")), str(d.get("value", "")), str(d.get("unit", "")))
    return {"ok": True, "id": rid}


@router.post("/parts")
def part_create(request: Request, d: Fields):
    pid = ctx(request).vault.add_part(d)
    return {"ok": True, "id": pid, "url": f"/parts/{pid}"}


@router.post("/parts/{pid}")
def part_update(request: Request, pid: str, d: Fields):
    ctx(request).vault.update_part(pid, d)
    return {"ok": True, "id": pid}


@router.post("/parts/{pid}/receive")
def part_receive(request: Request, pid: str):
    ctx(request).vault.receive_part(pid)
    return {"ok": True, "id": pid, "status": "in_stock"}


@router.post("/parts/{pid}/install")
def part_install(request: Request, pid: str, d: Fields):
    ctx(request).vault.install_part(pid, str(d.get("drone", "")), str(d.get("note") or ""))
    return {"ok": True, "id": pid, "status": "installed", "drone": d.get("drone")}


@router.post("/parts/{pid}/move")
def part_move(request: Request, pid: str, d: Fields):
    ctx(request).vault.move_part(pid, str(d.get("to", "")), str(d.get("note") or ""))
    return {"ok": True, "id": pid}


@router.post("/parts/{pid}/components")
def part_components(request: Request, pid: str, d: Fields):
    comp = d.get("components") if isinstance(d.get("components"), dict) else {k: v for k, v in d.items() if k != "components"}
    ctx(request).vault.set_component_settings(pid, comp)
    return {"ok": True, "id": pid}


@router.post("/flights")
def flight_create(request: Request, d: Fields):
    v = ctx(request).vault
    dur = d.get('duration_s')
    try:
        seconds = int(float(dur)) if dur not in (None, '') else int(float(d.get('minutes') or 0) * 60)
    except (ValueError, TypeError, OverflowError) as exc:
        raise BadInput('Duration must be a number') from exc
    attachments = {}
    for k in ('blackbox', 'edgetx_log'):
        up = d.get(k)
        if isinstance(up, UploadFile) and up.filename:
            if Path(up.filename).suffix.lower() not in FLIGHT_ATTACH_EXT[k]:
                raise BadInput('Unsupported log file type')
            data = up.file.read(UPLOAD_MAX_BYTES + 1)
            if len(data) > UPLOAD_MAX_BYTES:
                raise BadInput('Attachment larger than 25 MB')
            attachments[up.filename] = data
    notes = str(d.get('notes') or '')
    if d.get('dvr'):
        notes += '\nDVR: ' + str(d['dvr'])
    res = v.add_flight(str(d.get("drone", "")), str(d.get("battery") or "") or None, seconds,
                       str(d.get("site") or "") or None, str(d.get("outcome", "ok")), notes, attachments=attachments or None)
    out = {"ok": True, **res, "url": f"/flights/{res['drone']}/{res['dir']}"}
    if res["outcome"] != "ok":
        out["repair_url"] = f"/repairs/new?drone={res['drone']}&title={res['outcome']}%20on%20{res['date'][:10]}&flight={res['rel']}"
    return out


@router.post("/batteries")
def battery_create(request: Request, d: Fields):
    bid = ctx(request).vault.add_battery(d)
    return {"ok": True, "id": bid}


@router.post("/batteries/{bid}/ir")
def battery_ir(request: Request, bid: str, d: Fields):
    cells = d.get("cells")
    if isinstance(cells, str):
        cells = [x for x in cells.replace(",", " ").split() if x]
    try:
        cells = [float(x) for x in (cells or [])]
    except (TypeError, ValueError) as e:
        raise BadInput("cells must be numbers") from e
    ctx(request).vault.add_ir(bid, cells)
    return {"ok": True, "id": bid}


@router.post("/batteries/{bid}/status")
def battery_status(request: Request, bid: str, d: Fields):
    ctx(request).vault.set_battery_status(bid, str(d.get("status", "")))
    return {"ok": True, "id": bid, "status": d.get("status")}


@router.post("/batteries/{bid}/event")
def battery_event(request: Request, bid: str, d: Fields):
    ctx(request).vault.add_battery_event(bid, str(d.get("event", "")))
    return {"ok": True, "id": bid}


@router.post("/drones/{key}/changelog")
def changelog(request: Request, key: str, d: Fields):
    line = ctx(request).vault.add_changelog(key, str(d.get("text", "")))
    return {"ok": True, "line": line.strip()}


@router.post("/drones/{key}/issues")
def issue_add(request: Request, key: str, d: Fields):
    ctx(request).vault.add_issue(key, str(d.get("text", "")))
    return {"ok": True}


@router.post("/drones/{key}/issues/{index}/toggle")
def issue_toggle(request: Request, key: str, index: int):
    it = ctx(request).vault.toggle_issue(key, index)
    return {"ok": True, "index": it.index, "done": it.done, "text": it.text}


@router.post("/drones/{key}/checklist/{which}/{index}/toggle")
def checklist_toggle(request: Request, key: str, which: str, index: int):
    ctx(request).vault.toggle_checklist(key, which, index)
    return {"ok": True}


@router.post("/sites")
def site_create(request: Request, d: Fields):
    return {"ok": True, "id": ctx(request).vault.add_site(d)}


@router.post("/snapshot")
def snapshot(request: Request, d: Fields):
    job = start_job(ctx(request), {"note": d.get("note")})
    return {"ok": True, "job": job.id, "running": not job.done}


@router.post("/snapshot/import")
def snapshot_import(request: Request, d: Fields):
    res = ctx(request).vault.import_snapshot(str(d.get("text") or ""), str(d.get("note") or ""),
                                             str(d.get("drone") or "") or None)
    return {"ok": True, **res}


@router.get("/snapshot/{job_id}")
def snapshot_status(request: Request, job_id: str):
    job = ctx(request).runner.get(job_id)
    if not job:
        raise NotFound("job not found")
    return {"id": job.id, "done": job.done, "timed_out": job.timed_out, "returncode": job.returncode,
            "elapsed": round(job.elapsed, 1), "output": job.output, **job.parsed()}


@router.get('/dashboard')
def dashboard(request: Request):
    c = ctx(request)
    response = fleet(request)
    for item in response['drones']:
        key = item['key']
        snaps = c.vault.snapshots(key)
        dump = c.vault.latest_dump(key)
        checks = bfparse.lint(dump, c.vault.standard_switches()) if dump else []
        item.update(lint_red=sum(i.level == 'red' for i in checks), lint_yellow=sum(i.level == 'yellow' for i in checks),
                    drift=bool(bfparse.drift_flags(checks)), snapshots=len(snaps), installed=len(c.vault.bom(key)['installed']))
    return {**response, 'running': bool(c.runner.running()), 'dirty': c.vault.dirty_files(), 'orders': parts(request, status='ordered'),
            'warnings': [b for b in c.vault.batteries() if b['care']], 'radio': radio_card(c),
            'missing': seed.missing(c.vault), 'commits': c.vault.last_commits(6)}


@router.get('/snapshot-console')
def snapshot_console(request: Request):
    c = ctx(request)
    return {'drones': [{'key': d.key} for d in c.vault.drones()], 'usb': usb_ports(),
            'jobs': list(reversed(c.runner.jobs))[:5]}


@router.get('/phase2')
def phase2():
    return PHASE2


@router.get('/shopping')
def shopping(request: Request):
    c = ctx(request)
    return {'rows': [p for p in c.vault.parts() if p['status'] in ('wishlist', 'ordered')],
            'can_recheck': bool(c.settings.stock_script)}


@router.post('/shopping/recheck')
def recheck(request: Request):
    result = shopping_recheck(request)
    return {'output': bytes(result.body).decode()}


@router.get('/usb')
def usb():
    return {'ports': usb_ports()}


@router.get('/setup')
def setup(request: Request):
    c = ctx(request)
    return {'missing': seed.missing(c.vault), 'dirty': c.vault.dirty_files(), 'git': c.vault.is_git,
            'tool_available': c.runner.tool_ok, 'validation_errors': c.vault.validate_parts(),
            'fleet_json': c.vault.has_fleet}


@router.post('/setup/seed')
def seed_missing(request: Request):
    return {'created': seed.apply(ctx(request).vault)}


@router.post('/setup/adopt')
def adopt(request: Request, d: Fields):
    v = ctx(request).vault
    path = d.get('file')
    if not isinstance(path, str) or path not in v.dirty_files():
        raise BadInput('Select a pending file')
    return {'committed': v.adopt(path)}


@router.get('/spend')
def spend(request: Request):
    return ctx(request).vault.spend()


@router.get('/qr')
def qr(request: Request):
    return _qr_items(ctx(request), base_url(request))


@router.get('/notes/{stem}')
def note(request: Request, stem: str):
    v = ctx(request).vault
    p = v.note_by_stem(stem)
    if not p:
        raise NotFound('Note not found')
    return {'name': p.stem, 'html': render.render_markdown(p.read_text(), v.wikilink_targets())}


@router.get('/drones/{key}/workspace')
def workspace(request: Request, key: str):
    v = ctx(request).vault
    data = drone(request, key)
    dump = v.latest_dump(key)
    text = v.note_text(key)
    note = v.drone(key).note
    return {**data, 'dirty': bool(v.dirty_status(note)), 'note': note,
            'overview': render.render_markdown(overview_md(text), v.wikilink_targets()),
            'snapshots': [p.name for p in reversed(v.snapshots(key))], 'settings': bfparse.key_settings(dump) if dump else [],
            'tuning': {'master': dump.master, 'profiles': dump.profiles, 'rateprofiles': dump.rateprofiles} if dump else {},
            'ports': bfparse.port_map(dump, parse_ports_section(text)) if dump else parse_ports_section(text),
            'parts': parts(request, drone=key), 'batteries': [b for b in v.batteries() if key in (b.get('drones') or [])],
            'flights': v.flights(key), 'files': v.drone_files(key), 'photos': v.photos(key), 'tunes': tunes(request, key),
            'captions': v.photo_captions(key), 'changelog': v.changelog(key), 'docs': _drone_docs(v, key)}


@router.get('/drones/{key}/diff')
def diff(request: Request, key: str, a: str, b: str):
    v = ctx(request).vault
    return bfparse.diff_rows(v.snapshot_path(key, a).read_text(), v.snapshot_path(key, b).read_text())


@router.post('/drones/{key}/remap')
def remap(request: Request, key: str, d: Fields):
    text = ctx(request).vault.snapshot_path(key, str(d.get('snap', ''))).read_text()
    uarts = [s.strip().upper() for s in str(d.get('uarts', '')).split(',') if s.strip()]
    assignments = {k: str(d[k]).strip().upper() for k in bfparse.FUNCTION_GROUPS if d.get(k)}
    return bfparse.remap(text, str(d.get('target_board') or 'NEWBOARD'), uarts, assignments)


@router.post('/drones/{key}/checklist/{which}/add')
def checklist_add(request: Request, key: str, which: str, d: Fields):
    ctx(request).vault.add_checklist_item(key, which, str(d.get('text', '')))
    return {'ok': True}


@router.post('/drones/{key}/checklist/reset')
def reset(request: Request, key: str):
    ctx(request).vault.reset_preflight(key)
    return {'ok': True}


@router.post('/drones/{key}/photos')
def photo_upload(request: Request, key: str, d: Multipart):
    up = d.get('photo')
    if not isinstance(up, UploadFile) or not up.filename or Path(up.filename).suffix.lower() not in PHOTO_EXT:
        raise BadInput('Choose a raster image')
    data = up.file.read(UPLOAD_MAX_BYTES + 1)
    if len(data) > UPLOAD_MAX_BYTES:
        raise BadInput('Photo larger than 25 MB')
    rel = ctx(request).vault.add_photo(key, up.filename, data, str(d.get('repair') or '') or None, str(d.get('caption') or ''))
    return {'file': rel}


@router.get('/parts/{pid}')
def part(request: Request, pid: str):
    return ctx(request).vault.part(pid)


@router.get('/batteries/{bid}')
def battery(request: Request, bid: str):
    return ctx(request).vault.battery(bid)


@router.post('/batteries/{bid}/edit')
def edit_battery(request: Request, bid: str, d: Fields):
    allowed = {'cells','capacity_mah','chemistry','brand','bought','drones','cycles','notes'}
    ctx(request).vault.update_battery(bid, {k: v for k,v in d.items() if k in allowed})
    return {'ok': True}


@router.post('/sites/{sid}')
def edit_site(request: Request, sid: str, d: Fields):
    allowed = {'name','lat','lon','rules','permit','notes','last_flown'}
    try:
        ctx(request).vault.update_site(sid, {k:v for k,v in d.items() if k in allowed})
    except (ValueError, TypeError) as exc:
        raise BadInput('Invalid site coordinates or date') from exc
    return {'ok': True}


@router.post('/repairs/{rid}/parts')
def link_part(request: Request, rid: str, d: Fields):
    ctx(request).vault.link_repair_part(rid, str(d.get('part', '')), unlink=bool(d.get('unlink')))
    return {'ok': True}


@router.post('/repairs/{rid}/title')
def title(request: Request, rid: str, d: Fields):
    ctx(request).vault.set_repair_title(rid, str(d.get('title', '')))
    return {'ok': True}


@router.get('/flights/{key}/{dirname}')
def flight(request: Request, key: str, dirname: str):
    v = ctx(request).vault
    v.drone(key)
    return v.flight(key, dirname)


def _tune_dir(request, key):
    v = ctx(request).vault
    v.drone(key)
    path = v.path / 'tunes' / key
    if path.resolve() != v.path.resolve() / 'tunes' / key:
        raise BadInput('Invalid tune directory')
    return path


@router.get('/drones/{key}/tunes')
def tunes(request: Request, key: str):
    return sorted((p.name for p in _tune_dir(request, key).glob('*.json') if p.is_file() and not p.is_symlink()), reverse=True)


@router.get('/drones/{key}/tunes/{name}')
def tune(request: Request, key: str, name: str):
    path = _tune_dir(request, key) / name
    if not re.fullmatch(r'\d{8}T\d{12}Z\.json', name) or not path.is_file() or path.is_symlink():
        raise NotFound('Tune not found')
    return json.loads(path.read_text())


@router.post('/drones/{key}/tunes')
async def save_tune(request: Request, key: str):
    # Only the body is read on the event loop; the drone lookup and the write run on worker threads.
    path = await run_in_threadpool(_tune_dir, request, key)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 1024 * 1024:
            raise BadInput('Session exceeds 1 MB')
        raw.extend(chunk)
    return await run_in_threadpool(_store_tune, ctx(request).vault, key, path, bytes(raw))


def _store_tune(v, key: str, path: Path, raw: bytes) -> dict:
    session = parse_session(raw)
    with v.lock:   # the note is read and rewritten below: one critical section, taken and released on this thread
        now = dt.datetime.now(dt.timezone.utc)
        name = now.strftime('%Y%m%dT%H%M%S%fZ.json')
        if (path / name).exists():
            raise BadInput('Timestamp collision; retry')
        rel = f'tunes/{key}/{name}'
        note = v.drone(key).note
        line = f'- **{now.date()}** Saved tune `{rel}`\n'
        changes: dict[str, str | bytes] = {rel: json.dumps(session, ensure_ascii=False, indent=2) + '\n',
                   note: add_changelog_text(v.note_text(key), line)}
        if not v.is_git:
            raise BadInput('Saving tunes requires a git-backed vault')
        v.write_files(changes, f'fleet-app: save tune {key}')
        if v.dirty_status(rel):
            raise BadInput('Tune files were written but not committed; inspect vault status before retrying')
    return {'file': name}


# ---- reference docs (pinouts, wiring diagrams, manuals…) on a part or a drone ------------------
# {kind} is "parts" or "drones"; anything else is a 404 from the vault layer.

def _doc_json(d: dict) -> dict:
    return {**d, 'url': f"/api/{d['kind']}/{d['owner']}/docs/{d['id']}/file"}


def _drone_docs(v, key: str, type: str | None = None) -> dict:
    g = v.drone_docs(key, type)
    return {'types': DOC_TYPES, 'drone': [_doc_json(d) for d in g['drone']],
            'parts': [{**p, 'docs': [_doc_json(d) for d in p['docs']]} for p in g['parts']]}


@router.get('/{kind}/{owner}/docs')
def docs_list(request: Request, kind: str, owner: str, type: str = ''):
    """Part: list of its docs. Drone: {drone: [...], parts: [{id, name, category, status, docs}]}."""
    v = ctx(request).vault
    if kind == 'drones':
        v.drone(owner)
        return _drone_docs(v, owner, type or None)
    return [_doc_json(d) for d in v.docs(kind, owner, type or None)]


@router.post('/{kind}/{owner}/docs')
def doc_upload(request: Request, kind: str, owner: str, d: Multipart):
    up = d.get('file')
    if not isinstance(up, UploadFile) or not up.filename:
        raise BadInput('Choose a file (image, PDF, .txt or .md)')
    data = up.file.read(DOC_MAX_BYTES + 1)
    if len(data) > DOC_MAX_BYTES:
        raise BadInput(f'Doc larger than {DOC_MAX_BYTES // (1024 * 1024)} MB')
    doc = ctx(request).vault.add_doc(kind, owner, up.filename, data, str(d.get('type') or 'other'),
                                     str(d.get('caption') or ''), str(d.get('source_url') or ''),
                                     str(d.get('revision_note') or ''))
    return {'ok': True, **_doc_json(doc)}


@router.get('/{kind}/{owner}/docs/{doc_id}')
def doc_get(request: Request, kind: str, owner: str, doc_id: str):
    return _doc_json(ctx(request).vault.doc(kind, owner, doc_id))


@router.get('/{kind}/{owner}/docs/{doc_id}/file')
def doc_file(request: Request, kind: str, owner: str, doc_id: str):
    v = ctx(request).vault
    d = v.doc(kind, owner, doc_id)
    return user_file_response(v.doc_file(kind, owner, doc_id), filename=d['file'], media=d['media'] or None)


@router.post('/{kind}/{owner}/docs/{doc_id}/delete')
@router.delete('/{kind}/{owner}/docs/{doc_id}')
def doc_delete(request: Request, kind: str, owner: str, doc_id: str):
    ctx(request).vault.delete_doc(kind, owner, doc_id)
    return {'ok': True, 'deleted': doc_id}
