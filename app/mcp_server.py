"""MCP server for the FPV Fleet Manager — exposes the app's JSON API as AI tools.

Thin wrapper: every tool is one call to the running app's /api, so the app keeps doing the
validation, dirty-file guard (409), git commits and changelog formatting. Nothing here talks
to a drone; there is no tool that writes to a flight controller.

Install the optional dependency first:  pip install 'fleet-app[mcp]'
Run (stdio):  python -m app.mcp_server

Environment:
  FLEET_URL                    the app (default https://127.0.0.1:8787; use http://… without TLS)
  FLEET_CA                     CA file for HTTPS (default ~/.config/fleet-app/tls/ca.crt; "0" skips verification)
  FLEET_TOKEN                  only if the app has a token; sent as `Authorization: Bearer`
  FLEET_MCP_INSTRUCTIONS_FILE  text file with your own instructions for the model, appended to the built-in ones
  FLEET_MCP_INSTRUCTIONS_MODE  "append" (default) or "replace" (use only your file)
  FLEET_MCP_UPLOAD_DIR         the one directory add_doc may read local files from (unset = local paths refused)
"""
from __future__ import annotations

import base64
import binascii
import os
from pathlib import Path
from typing import Any

import logging

try:
    import httpx
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations
except ImportError as e:  # pragma: no cover - exercised only without the extra installed
    raise ImportError("app.mcp_server needs the optional MCP dependencies: pip install 'fleet-app[mcp]'") from e

BASE = os.environ.get("FLEET_URL", "https://127.0.0.1:8787").rstrip("/")
_ca = os.environ.get("FLEET_CA", str(Path("~/.config/fleet-app/tls/ca.crt").expanduser()))
VERIFY: Any = False if _ca == "0" else (_ca if Path(_ca).exists() else True)
TOKEN = os.environ.get("FLEET_TOKEN") or None
MAX_DOC_BYTES = 25 * 1024 * 1024

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
DELETE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)

INSTRUCTIONS = (
    "An FPV drone fleet notebook (a git-backed vault of notes is the source of truth; every write is a git commit). "
    "Start with fleet_status, then get_drone for details. Drone keys are the short slugs fleet_status lists. "
    "Part status: wishlist (researched, NOT bought), ordered, in_stock, installed, damaged, used, returned. "
    "Only mark parts ordered/received when the user says so. Never store radio bind phrases or other secrets. "
    "Reference docs (pinouts, wiring diagrams, manuals) hang off a part or a drone: list_docs / add_doc / delete_doc. "
    "Say in revision_note which board revision a diagram was made for and whether it was verified on the actual board. "
    "A 409 error means that file has uncommitted edits in the vault — tell the user, don't retry."
)


def load_instructions(env: Any = None) -> str:
    """Built-in instructions, plus (or replaced by) the operator's own file."""
    env = os.environ if env is None else env
    path = (env.get("FLEET_MCP_INSTRUCTIONS_FILE") or "").strip()
    if not path:
        return INSTRUCTIONS
    try:
        own = Path(path).expanduser().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as e:
        raise SystemExit(f"fleet-app MCP: cannot read FLEET_MCP_INSTRUCTIONS_FILE ({path}): {e}") from None
    if (env.get("FLEET_MCP_INSTRUCTIONS_MODE") or "append").strip().lower() == "replace":
        return own or INSTRUCTIONS
    return (INSTRUCTIONS + "\n\n" + own) if own else INSTRUCTIONS


mcp = MCPServer(name="fpv-fleet", instructions=load_instructions())


class FleetError(ToolError):
    """Shown verbatim to the model (HTTP status + the app's message)."""


def _call(method: str, path: str, params: dict | None = None, body: dict | None = None,
          upload: tuple[str, bytes] | None = None) -> Any:
    """`upload` = (filename, bytes): send `body` as multipart form fields with the file in field `file`."""
    if any(seg in ("", ".", "..") for seg in path.split("/")[1:]) or any(ch in path for ch in "?#\\%"):
        raise FleetError("invalid identifier: ids and keys cannot contain '/', '..', '?', '#' or '%'")
    headers = {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}
    clean = {k: v for k, v in (body or {}).items() if v is not None}
    q = {k: v for k, v in (params or {}).items() if v not in (None, "")}
    try:
        with httpx.Client(base_url=BASE, verify=VERIFY, timeout=60, headers=headers) as c:
            if upload:
                r = c.post("/api" + path, params=q, data=clean, files={"file": upload})
            else:
                r = c.request(method, "/api" + path, params=q, json=clean if method == "POST" else None)
    except httpx.HTTPError as e:
        raise FleetError(f"fleet app unreachable at {BASE}: {e} (is the app running, and is FLEET_URL right?)") from e
    try:
        data = r.json()
    except ValueError:
        data = {"text": r.text[:2000]}
    if r.status_code >= 400:
        detail = (data.get("error") or data.get("detail") or data) if isinstance(data, dict) else data
        raise FleetError(f"HTTP {r.status_code}: {detail}")
    # one JSON object per result (bare lists would be split into one content block per item)
    return {"count": len(data), "items": data} if isinstance(data, list) else data


# ---- read ---------------------------------------------------------------------------------------

@mcp.tool(annotations=READ)
def fleet_status() -> Any:
    """All drones: FC, firmware, last config snapshot, open issues/repairs, grounded/flight-ready, and USB devices on the host."""
    return _call("GET", "/fleet")


@mcp.tool(annotations=READ)
def get_drone(key: str) -> Any:
    """One drone: decoded Betaflight config (aux switches, serial ports, rates), lint findings, issues, changelog, BOM, repairs, checklist."""
    return _call("GET", f"/drones/{key}")


@mcp.tool(annotations=READ)
def lint_config(key: str) -> Any:
    """Config lint for a drone's latest snapshot (failsafe, switch-map drift vs fleet standard, ports, etc.)."""
    return _call("GET", f"/lint/{key}")


@mcp.tool(annotations=READ)
def search(query: str) -> Any:
    """Full-text search across notes, repairs, parts, configs."""
    return _call("GET", "/search", {"q": query})


@mcp.tool(annotations=READ)
def list_parts(status: str = "", drone: str = "") -> Any:
    """Parts inventory. Filter by status (wishlist|ordered|in_stock|installed|damaged|used|returned) and/or drone key."""
    return _call("GET", "/parts", {"status": status, "drone": drone})


@mcp.tool(annotations=READ)
def list_batteries() -> Any:
    """Battery packs with cycles, IR history, status and storage warnings."""
    return _call("GET", "/batteries")


@mcp.tool(annotations=READ)
def list_repairs(status: str = "", drone: str = "") -> Any:
    """Repair tickets, optionally filtered by status or drone."""
    return _call("GET", "/repairs", {"status": status, "drone": drone})


@mcp.tool(annotations=READ)
def get_repair(repair_id: str) -> Any:
    """Full repair ticket (metadata, body, dated log), e.g. R-0001."""
    return _call("GET", f"/repairs/{repair_id}")


@mcp.tool(annotations=READ)
def list_flights(drone: str = "") -> Any:
    """Flight log entries, optionally for one drone."""
    return _call("GET", "/flights", {"drone": drone})


@mcp.tool(annotations=READ)
def list_sites() -> Any:
    """Flying sites with airspace notes."""
    return _call("GET", "/sites")


@mcp.tool(annotations=READ)
def snapshot_status(job_id: str) -> Any:
    """Progress/result of a USB config snapshot job started with start_usb_snapshot."""
    return _call("GET", f"/snapshot/{job_id}")


# ---- write: repairs -----------------------------------------------------------------------------

@mcp.tool(annotations=WRITE)
def create_repair(drone: str, title: str, symptoms: str = "", parts: list[str] | None = None,
                  status: str = "open", log: str = "") -> Any:
    """Open a repair ticket (grounds the drone until closed). parts = part ids involved."""
    return _call("POST", "/repairs", body={"drone": drone, "title": title, "symptoms": symptoms,
                                           "parts": parts or [], "status": status, "log": log})


@mcp.tool(annotations=WRITE)
def repair_log(repair_id: str, text: str) -> Any:
    """Append a dated log line to a repair ticket."""
    return _call("POST", f"/repairs/{repair_id}/log", body={"text": text})


@mcp.tool(annotations=WRITE)
def repair_set_status(repair_id: str, status: str) -> Any:
    """Change repair status: open, diagnosing, waiting_parts, repairing, testing, closed, wontfix."""
    return _call("POST", f"/repairs/{repair_id}/status", body={"status": status})


@mcp.tool(annotations=WRITE)
def repair_measure(repair_id: str, label: str, value: str, unit: str = "") -> Any:
    """Record a bench measurement on a repair (e.g. label='3V3 to GND', value='14.1', unit='ohm')."""
    return _call("POST", f"/repairs/{repair_id}/measure", body={"label": label, "value": value, "unit": unit})


# ---- write: parts -------------------------------------------------------------------------------

@mcp.tool(annotations=WRITE)
def add_part(name: str, category: str, status: str = "wishlist", qty: int = 1, url: str = "",
             price: float | None = None, vendor: str = "", drone: str = "", notes: str = "") -> Any:
    """Add a part. Use status='wishlist' for researched-but-not-bought items."""
    return _call("POST", "/parts", body={"name": name, "category": category, "status": status, "qty": qty,
                                         "url": url, "price": price, "vendor": vendor, "drone": drone, "notes": notes})


@mcp.tool(annotations=WRITE)
def update_part(part_id: str, fields: dict) -> Any:
    """Update fields on a part, e.g. {"status": "ordered", "order": "112-…", "tracking": "1Z…"}. Editable: name,
    category, qty, status, drone, for_drone, repair, vendor, url (http/https), price, ordered, eta, received, bought,
    tracking, order, notes, components. An empty value clears a field."""
    return _call("POST", f"/parts/{part_id}", body=fields)


@mcp.tool(annotations=WRITE)
def receive_part(part_id: str) -> Any:
    """Mark an ordered part as received (in_stock)."""
    return _call("POST", f"/parts/{part_id}/receive")


@mcp.tool(annotations=WRITE)
def install_part(part_id: str, drone: str, note: str = "") -> Any:
    """Install a part on a drone (records move history + drone changelog)."""
    return _call("POST", f"/parts/{part_id}/install", body={"drone": drone, "note": note})


@mcp.tool(annotations=WRITE)
def move_part(part_id: str, to: str, note: str = "") -> Any:
    """Move a part to another drone key or 'spares'/'donor'."""
    return _call("POST", f"/parts/{part_id}/move", body={"to": to, "note": note})


@mcp.tool(annotations=WRITE)
def set_component_settings(part_id: str, settings: dict) -> Any:
    """Store non-Betaflight component settings (AM32/Bluejay ESC, ELRS RX, VTX, GPS). Never include bind phrases."""
    return _call("POST", f"/parts/{part_id}/components", body={"components": settings})


# ---- reference docs (pinouts, wiring diagrams, manuals) ------------------------------------------

def _doc_owner(part_id: str, drone: str) -> str:
    if bool(part_id) == bool(drone):
        raise FleetError("give exactly one of part_id or drone")
    return f"/parts/{part_id}" if part_id else f"/drones/{drone}"


@mcp.tool(annotations=READ)
def list_docs(part_id: str = "", drone: str = "", type: str = "") -> Any:
    """Reference docs for a part (list) or a drone (drone-level docs + the docs of each part on it, grouped by part).
    Optional type filter: pinout, wiring, schematic, manual, datasheet, photo, other. Each doc has id, caption,
    revision_note, source_url and a `url` (path on the fleet app) to fetch the file."""
    return _call("GET", _doc_owner(part_id, drone) + "/docs", {"type": type})


def local_upload(path: str, env: Any = None) -> Path:
    """Resolve a tool-supplied path to a file inside FLEET_MCP_UPLOAD_DIR, or refuse.

    The model chooses `path`, and a prompt-injected model could ask for any file the server can read,
    so local reads are off unless the operator names one directory; symlinks and `..` cannot leave it."""
    env = os.environ if env is None else env
    root = (env.get("FLEET_MCP_UPLOAD_DIR") or "").strip()
    if not root:
        raise FleetError("local file paths are disabled; send content_base64 + filename instead "
                         "(the operator can allow one directory with FLEET_MCP_UPLOAD_DIR)")
    base = Path(root).expanduser().resolve()
    f = Path(path).expanduser()
    f = (f if f.is_absolute() else base / f).resolve()
    if f == base or not f.is_relative_to(base):
        raise FleetError(f"path must be a file inside the upload directory {base}")
    if not f.is_file():
        raise FleetError(f"no such file in the upload directory: {f.relative_to(base)}")
    if f.stat().st_size > MAX_DOC_BYTES:
        raise FleetError("file larger than 25 MB")
    return f


@mcp.tool(annotations=WRITE)
def add_doc(part_id: str = "", drone: str = "", path: str = "", content_base64: str = "", filename: str = "",
            type: str = "other", caption: str = "", source_url: str = "", revision_note: str = "") -> Any:
    """Attach a reference doc (png/jpg/webp/gif/avif image, PDF, .txt or .md; 25 MB max) to a part or a drone.
    Give `content_base64` + `filename`, or `path`: a file inside the upload directory the operator configured
    (FLEET_MCP_UPLOAD_DIR; local paths are refused when it is not set).
    type: pinout, wiring, schematic, manual, datasheet, photo, other. revision_note = which board revision the doc
    applies to / whether it is verified on the actual board (e.g. 'rev A diagram, NOT verified on the rev B board')."""
    target = _doc_owner(part_id, drone)
    if bool(path) == bool(content_base64):
        raise FleetError("give exactly one of path or content_base64")
    if path:
        f = local_upload(path)
        data, name = f.read_bytes(), filename or f.name
    else:
        if not filename:
            raise FleetError("filename is required with content_base64")
        try:
            data, name = base64.b64decode(content_base64, validate=True), filename
        except (binascii.Error, ValueError) as e:
            raise FleetError(f"content_base64 is not valid base64: {e}") from e
    return _call("POST", target + "/docs", upload=(name, data),
                 body={"type": type, "caption": caption, "source_url": source_url, "revision_note": revision_note})


@mcp.tool(annotations=DELETE)
def delete_doc(doc_id: str, part_id: str = "", drone: str = "") -> Any:
    """Delete one reference doc (file + metadata, one vault commit; git history keeps it). doc_id from list_docs."""
    return _call("POST", f"{_doc_owner(part_id, drone)}/docs/{doc_id}/delete")


# ---- write: flights / batteries -----------------------------------------------------------------

@mcp.tool(annotations=WRITE)
def log_flight(drone: str, minutes: float, battery: str = "", site: str = "", outcome: str = "ok", notes: str = "") -> Any:
    """Log a flight (increments the pack's cycle count). outcome: ok, crash, drop, failsafe (non-ok links to a new repair)."""
    return _call("POST", "/flights", body={"drone": drone, "minutes": minutes, "battery": battery,
                                           "site": site, "outcome": outcome, "notes": notes})


@mcp.tool(annotations=WRITE)
def add_battery(id: str, cells: int, capacity_mah: int, brand: str = "", chemistry: str = "lipo",
                drones: list[str] | None = None, notes: str = "") -> Any:
    """Register a pack; id is the label written on it."""
    return _call("POST", "/batteries", body={"id": id, "cells": cells, "capacity_mah": capacity_mah, "brand": brand,
                                             "chemistry": chemistry, "drones": drones or [], "notes": notes})


@mcp.tool(annotations=WRITE)
def battery_ir(battery_id: str, cells_mohm: list[float]) -> Any:
    """Record per-cell internal resistance readings in milliohms."""
    return _call("POST", f"/batteries/{battery_id}/ir", body={"cells": cells_mohm})


@mcp.tool(annotations=WRITE)
def battery_status(battery_id: str, status: str) -> Any:
    """Set pack status: active, storage, retired, damaged."""
    return _call("POST", f"/batteries/{battery_id}/status", body={"status": status})


@mcp.tool(annotations=WRITE)
def battery_event(battery_id: str, event: str) -> Any:
    """Log a pack event: charged, storage, flown, discharged (drives storage warnings)."""
    return _call("POST", f"/batteries/{battery_id}/event", body={"event": event})


# ---- write: drone notes / configs ---------------------------------------------------------------

@mcp.tool(annotations=WRITE)
def add_changelog(drone: str, text: str) -> Any:
    """Add a dated changelog line to a drone's note."""
    return _call("POST", f"/drones/{drone}/changelog", body={"text": text})


@mcp.tool(annotations=WRITE)
def add_issue(drone: str, text: str) -> Any:
    """Add an open issue (checkbox) to a drone."""
    return _call("POST", f"/drones/{drone}/issues", body={"text": text})


@mcp.tool(annotations=WRITE)
def toggle_issue(drone: str, index: int) -> Any:
    """Tick/untick an issue by index (see get_drone issues)."""
    return _call("POST", f"/drones/{drone}/issues/{index}/toggle")


@mcp.tool(annotations=WRITE)
def import_config_dump(text: str, drone: str = "", note: str = "") -> Any:
    """Save a Betaflight `version` + `diff all` text dump as a snapshot (auto-detects drone; skipped if unchanged)."""
    return _call("POST", "/snapshot/import", body={"text": text, "drone": drone, "note": note})


@mcp.tool(annotations=WRITE)
def start_usb_snapshot(note: str = "") -> Any:
    """Read-only config pull from a quad plugged into the app host, via the host snapshot tool the operator
    configured (FLEET_TOOL). Fails with 400 when none is configured. Poll snapshot_status."""
    return _call("POST", "/snapshot", body={"note": note})


def main() -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    mcp.run("stdio")


if __name__ == "__main__":
    main()
