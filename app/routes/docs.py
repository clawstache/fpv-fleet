"""Reference docs (pinouts, wiring diagrams, schematics, manuals, datasheets) on part and drone pages.

The HTML counterpart of /api/{kind}/{owner}/docs. Listing, upload, file serving and delete all go
through the same vault calls as the API, so the type allow-list, content check, size cap and path
checks are the same ones."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Request
from ruamel.yaml.error import YAMLError
from starlette.datastructures import UploadFile

from ..vault import DOC_MAX_BYTES, DOC_TYPES, BadInput, NotFound, VaultError
from ..web import Fields, Multipart, ctx, redirect, safe_next, user_file_response

router = APIRouter()

# vault kind -> first URL segment of the owner's page
PAGE = {"parts": "/parts", "drones": "/drone"}


def _home(kind: str, owner: str) -> str:
    """Where a doc's owner shows its docs."""
    return f"/parts/{owner}#docs" if kind == "parts" else f"/drone/{owner}?tab=docs"


def _with_urls(d: dict) -> dict:
    base = f"{PAGE[d['kind']]}/{d['owner']}/docs/{quote(str(d.get('id')), safe='')}"
    return {**d, "url": base + "/file", "delete_url": base + "/delete"}


def docs_view(v, kind: str, owner: str, doc_type: str = "") -> dict:
    """What the docs panel of a page needs.

    A part has one group (its own docs). A drone has one group per part that carries docs, then a
    last group for docs attached to the drone itself. `counts` always covers every doc, so the type
    filter can show how many there are of each type while only `active` ones are listed.

    A docs.yaml that was edited into something unreadable is reported in `error` instead of taking
    the whole part or drone page down with it."""
    active = doc_type if doc_type in DOC_TYPES else ""
    error = ""
    try:
        if kind == "drones":
            g = v.drone_docs(owner)
            groups = [{"part": p, "docs": p["docs"]} for p in g["parts"]] + [{"part": None, "docs": g["drone"]}]
        else:
            groups = [{"part": None, "docs": v.docs(kind, owner)}]
    except NotFound:
        raise
    except (VaultError, YAMLError, AttributeError, TypeError) as e:
        groups = [{"part": None, "docs": []}]
        error = " ".join(str(e).split())[:300] or e.__class__.__name__
    every = [d for grp in groups for d in grp["docs"]]
    counts = [(t, n) for t in DOC_TYPES if (n := sum(1 for d in every if d.get("type") == t))]
    for grp in groups:
        grp["docs"] = [_with_urls(d) for d in grp["docs"] if not active or d.get("type") == active]
    return {"kind": kind, "owner": owner, "active": active, "total": len(every), "counts": counts, "groups": groups, "error": error,
            "shown": sum(len(grp["docs"]) for grp in groups), "types": DOC_TYPES,
            "max_mb": DOC_MAX_BYTES // (1024 * 1024), "upload_url": f"{PAGE[kind]}/{owner}/docs"}


def _readable(v, kind: str, owner: str) -> None:
    """404 for an unknown part or drone; 400, not a server error, when its docs.yaml is not a readable list."""
    try:
        v.docs(kind, owner)
    except NotFound:
        raise
    except (VaultError, YAMLError, AttributeError, TypeError) as e:
        raise BadInput(f"docs/{kind}/{owner}/docs.yaml cannot be read; fix or restore it in the vault first") from e


def _upload(request: Request, kind: str, owner: str, f) -> object:
    v = ctx(request).vault
    _readable(v, kind, owner)   # before anything is read from the upload
    up = f.get("file")
    if not isinstance(up, UploadFile) or not up.filename:
        raise BadInput("choose a file (image, PDF, .txt or .md)")
    data = up.file.read(DOC_MAX_BYTES + 1)
    if len(data) > DOC_MAX_BYTES:
        raise BadInput(f"doc larger than {DOC_MAX_BYTES // (1024 * 1024)} MB")
    doc = v.add_doc(kind, owner, up.filename, data, str(f.get("type") or "other"), str(f.get("caption") or ""),
                    str(f.get("source_url") or ""), str(f.get("revision_note") or ""))
    return redirect(safe_next(f.get("next"), _home(kind, owner)), f"added {doc['type']} doc {doc['name']}")


def _file(request: Request, kind: str, owner: str, doc_id: str):
    v = ctx(request).vault
    _readable(v, kind, owner)
    d = v.doc(kind, owner, doc_id)   # only files listed in the owner's docs.yaml are reachable
    return user_file_response(v.doc_file(kind, owner, doc_id), filename=d["file"], media=d["media"] or None)


def _delete(request: Request, kind: str, owner: str, doc_id: str, data: dict):
    _readable(ctx(request).vault, kind, owner)
    ctx(request).vault.delete_doc(kind, owner, doc_id)
    return redirect(safe_next(data.get("next"), _home(kind, owner)), "doc deleted (still in the vault's git history)")


@router.post("/parts/{pid}/docs")
def part_doc_upload(request: Request, pid: str, f: Multipart):
    return _upload(request, "parts", pid, f)


@router.get("/parts/{pid}/docs/{doc_id}/file")
def part_doc_file(request: Request, pid: str, doc_id: str):
    return _file(request, "parts", pid, doc_id)


@router.post("/parts/{pid}/docs/{doc_id}/delete")
def part_doc_delete(request: Request, pid: str, doc_id: str, data: Fields):
    return _delete(request, "parts", pid, doc_id, data)


@router.post("/drone/{key}/docs")
def drone_doc_upload(request: Request, key: str, f: Multipart):
    return _upload(request, "drones", key, f)


@router.get("/drone/{key}/docs/{doc_id}/file")
def drone_doc_file(request: Request, key: str, doc_id: str):
    return _file(request, "drones", key, doc_id)


@router.post("/drone/{key}/docs/{doc_id}/delete")
def drone_doc_delete(request: Request, key: str, doc_id: str, data: Fields):
    return _delete(request, "drones", key, doc_id, data)
