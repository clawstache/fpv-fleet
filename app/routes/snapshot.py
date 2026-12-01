"""Snapshot page: Web Serial / paste import, plus the optional host tool (FLEET_TOOL) polled by htmx."""
from __future__ import annotations

from fastapi import APIRouter, Request

from ..snapshot import PORT_RE, usb_ports
from ..vault import BadInput, NotFound
from ..web import Fields, ctx, fragment, is_htmx, page, redirect

router = APIRouter()


@router.get("/snapshot")
def snapshot_page(request: Request):
    c = ctx(request)
    job = c.runner.running()
    recent = sorted(c.runner.jobs.values(), key=lambda j: j.started, reverse=True)[:5]
    return page(request, "snapshot.html", usb=usb_ports(), job=job, recent=recent, runner=c.runner, drones=c.vault.drones())


@router.post("/snapshot/run")
def snapshot_run(request: Request, data: Fields):
    c = ctx(request)
    job = start_job(c, data)
    if is_htmx(request):
        return fragment(request, "_snapshot_job.html", job=job, info=job.parsed(), drones=c.vault.drones())
    return redirect(f"/snapshot/job/{job.id}")


def start_job(c, data: dict):
    """Start the host snapshot tool; 400 when it is not configured or the port is not a USB serial device."""
    if not c.runner.tool_ok:
        raise BadInput("Host snapshot is off: FLEET_TOOL is not set to an executable. Use Web Serial or paste a dump.")
    port = str(data.get("port") or "").strip()
    if port and not PORT_RE.fullmatch(port):
        raise BadInput("port must be a USB serial device such as /dev/ttyACM0")
    return c.runner.start(str(data.get("note") or ""), port or None)


@router.get("/snapshot/job/{job_id}")
def snapshot_job(request: Request, job_id: str):
    c = ctx(request)
    job = c.runner.get(job_id)
    if not job:
        raise NotFound("job not found")
    info = job.parsed()
    if is_htmx(request):
        return fragment(request, "_snapshot_job.html", job=job, info=info, drones=c.vault.drones())
    return page(request, "snapshot.html", usb=usb_ports(), job=job, recent=[], runner=c.runner, info=info, drones=c.vault.drones())


@router.get("/snapshot/usb")
def snapshot_usb(request: Request):
    return fragment(request, "_usb.html", usb=usb_ports())


@router.post("/snapshot/import")
def snapshot_import(request: Request, data: Fields):
    """Dump captured in the browser (Web Serial) or pasted."""
    c = ctx(request)
    res = c.vault.import_snapshot(str(data.get("text") or ""), str(data.get("note") or ""),
                                  str(data.get("drone") or "") or None)
    if is_htmx(request) or request.headers.get("x-fleet-fetch"):
        return fragment(request, "_snapshot_import.html", res=res)
    return redirect(f"/drone/{res['key']}?tab=config")
