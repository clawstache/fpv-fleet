"""End-to-end MCP smoke: real stdio MCP client -> app.mcp_server -> running app (HTTPS) on a temp
git repo built from the synthetic test fixture. Needs the optional extra: pip install -e '.[mcp]'
and openssl (for scripts/make-cert.sh).

Usage: python scripts/mcp_smoke.py   (with the project's virtualenv active; never touches a real vault)
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests.conftest import make_vault  # noqa: E402

PY = sys.executable


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def text(res) -> object:
    out = "".join(getattr(c, "text", "") for c in res.content)
    try:
        return json.loads(out)
    except ValueError:
        return out


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


def is_err(res) -> bool:
    return bool(getattr(res, "is_error", None) or getattr(res, "isError", None))


async def docs(s: ClientSession, url: str, ca: str, tmp: Path) -> None:
    """Reference docs: local-path PDF upload, base64 PNG upload, type filter, drone grouping, delete, error paths."""
    part, drone = "d5-esc-4in1", "demo-5in"
    pdf = tmp / "esc manual.pdf"
    pdf.write_bytes(PDF)
    a = text(await s.call_tool("add_doc", {"part_id": part, "path": str(pdf), "type": "manual", "caption": "smoke manual",
                                           "source_url": "https://example.test/m.pdf", "revision_note": "rev A only"}))
    assert a["ok"] and a["type"] == "manual" and a["path"].startswith(f"docs/parts/{part}/"), a
    b = text(await s.call_tool("add_doc", {"part_id": part, "content_base64": base64.b64encode(PNG).decode(),
                                           "filename": "pinout.png", "type": "pinout"}))
    assert b["ok"] and b["is_image"], b
    c = text(await s.call_tool("add_doc", {"drone": drone, "path": str(pdf), "type": "wiring"}))
    assert c["ok"] and c["path"].startswith(f"docs/drones/{drone}/"), c
    got = httpx.get(url + a["url"], verify=ca)
    assert got.status_code == 200 and got.content == PDF and got.headers["content-type"] == "application/pdf"
    listed = text(await s.call_tool("list_docs", {"part_id": part}))
    assert listed["count"] == 2 and {d["id"] for d in listed["items"]} == {a["id"], b["id"]}, listed
    only = text(await s.call_tool("list_docs", {"part_id": part, "type": "pinout"}))
    assert [d["id"] for d in only["items"]] == [b["id"]], only
    grouped = text(await s.call_tool("list_docs", {"drone": drone}))
    assert [d["id"] for d in grouped["drone"]] == [c["id"]] and [(p["id"], len(p["docs"])) for p in grouped["parts"]] == [(part, 2)]
    print("docs:", [d["path"] for d in listed["items"]], "| drone groups:", [(p["id"], len(p["docs"])) for p in grouped["parts"]])
    outside = tmp.parent / (tmp.name + "-outside.txt")     # readable by the server process, but not in the upload dir
    outside.write_text("must never be uploaded\n")
    try:
        r = await s.call_tool("add_doc", {"part_id": part, "path": str(outside), "filename": "notes.txt"})
        assert is_err(r) and "inside the upload directory" in str(text(r)), text(r)
        r = await s.call_tool("add_doc", {"part_id": part, "path": "../" + outside.name, "filename": "notes.txt"})
        assert is_err(r) and "inside the upload directory" in str(text(r)), text(r)
    finally:
        outside.unlink()
    for bad in ({"part_id": part, "path": str(tmp / "missing.pdf")}, {"part_id": part, "drone": drone, "path": str(pdf)},
                {"path": str(pdf)}, {"part_id": "nope", "path": str(pdf)}, {"part_id": part, "path": str(pdf), "type": "selfie"},
                {"part_id": part, "content_base64": "@@@", "filename": "x.png"}):
        assert is_err(await s.call_tool("add_doc", bad)), bad
    svg = tmp / "x.svg"
    svg.write_text("<svg/>")
    r = await s.call_tool("add_doc", {"part_id": part, "path": str(svg)})
    assert is_err(r) and "400" in str(text(r)), text(r)
    d = text(await s.call_tool("delete_doc", {"part_id": part, "doc_id": a["id"]}))
    assert d == {"ok": True, "deleted": a["id"]}, d
    assert httpx.get(url + a["url"], verify=ca).status_code == 404
    assert text(await s.call_tool("list_docs", {"part_id": part}))["count"] == 1
    r = await s.call_tool("delete_doc", {"part_id": part, "doc_id": "../docs.yaml"})   # refused before any request is made
    assert is_err(r) and "invalid identifier" in str(text(r)), text(r)
    r = await s.call_tool("delete_doc", {"part_id": part, "doc_id": "no-such-doc"})
    assert is_err(r) and "404" in str(text(r)), text(r)
    assert text(await s.call_tool("list_docs", {"part_id": part}))["count"] == 1
    log = subprocess.run(["git", "-C", str(tmp / "vault"), "log", "-4", "--pretty=%s"], capture_output=True, text=True).stdout
    assert "delete doc for part" in log and "add wiring doc for drone" in log, log
    print("docs OK (path inside the upload dir + base64 upload, path outside refused, filter, grouping, delete, error paths)")


async def run(url: str, ca: str, tmp: Path) -> None:
    params = StdioServerParameters(command=PY, args=["-m", "app.mcp_server"], cwd=str(ROOT),
                                   env={"FLEET_URL": url, "FLEET_CA": ca, "PATH": os.environ["PATH"],
                                        "FLEET_MCP_UPLOAD_DIR": str(tmp)})
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        tools = [t.name for t in (await s.list_tools()).tools]
        print(f"tools ({len(tools)}):", ", ".join(tools))
        assert {"fleet_status", "get_drone", "repair_log", "import_config_dump", "list_docs", "add_doc", "delete_doc"} <= set(tools)
        fleet = text(await s.call_tool("fleet_status", {}))
        keys = [d["key"] for d in fleet["drones"]]
        print("fleet:", [(d["key"], d["grounded"]) for d in fleet["drones"]])
        assert "demo-5in" in keys
        d = text(await s.call_tool("get_drone", {"key": "demo-5in"}))
        assert d["config"]["board"], d
        print("demo-5in board:", d["config"]["board"], "lint:", len(d["lint"]))
        res = text(await s.call_tool("add_issue", {"drone": "demo-3in", "text": "mcp smoke issue"}))
        assert res == {"ok": True} or res.get("ok"), res
        d3 = text(await s.call_tool("get_drone", {"key": "demo-3in"}))
        assert any("mcp smoke issue" in i["text"] for i in d3["issues"])
        bad = await s.call_tool("get_drone", {"key": "nope"})
        print("error path:", bad.is_error if hasattr(bad, "is_error") else bad.isError, repr(text(bad))[:300])
        assert (getattr(bad, "is_error", None) or getattr(bad, "isError", None)) and "404" in str(text(bad))
        parts = text(await s.call_tool("list_parts", {"status": "wishlist"}))
        assert parts["count"] == len(parts["items"]) and all(p["status"] == "wishlist" for p in parts["items"])
        print("wishlist parts:", parts["count"])
        await docs(s, url, ca, tmp)
    print("MCP smoke OK")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="fleet-mcp-"))
    make_vault(tmp)
    tls = tmp / "tls"
    subprocess.run(["bash", str(ROOT / "scripts/make-cert.sh")], env={**os.environ, "FLEET_TLS_DIR": str(tls)},
                   check=True, capture_output=True)
    port = free_port()
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("FLEET_")},
           "FLEET_VAULT": str(tmp / "vault"), "FLEET_DB": str(tmp / "idx.sqlite"),
           "FLEET_HOST": "127.0.0.1", "FLEET_PORT": str(port),
           "FLEET_SSL_CERT": str(tls / "server.crt"), "FLEET_SSL_KEY": str(tls / "server.key")}
    srv = subprocess.Popen([PY, "-m", "app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"https://127.0.0.1:{port}"
    try:
        for _ in range(50):
            try:
                if httpx.get(url + "/healthz", verify=str(tls / "ca.crt")).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        asyncio.run(run(url, str(tls / "ca.crt"), tmp))
        return 0
    finally:
        srv.terminate()
        srv.wait(10)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
