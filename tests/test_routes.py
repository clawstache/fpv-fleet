"""HTML + API route coverage: every write action through the web layer (TestClient)."""
from __future__ import annotations

import re

from app import seed


def test_dashboard_and_setup_flow(client, vault_dir):
    r = client.get("/")
    assert r.status_code == 200 and "Kestrel" in r.text and "GROUNDED" in r.text and "Demo radio" in r.text
    # dirty warning + adopt
    (vault_dir / "Index.md").write_text((vault_dir / "Index.md").read_text() + "\nedit\n")
    assert "uncommitted changes" in client.get("/").text
    r = client.post("/vault/adopt", data={"file": "Index.md", "next": "/setup"}, follow_redirects=False)
    assert r.status_code == 303 and "committed" in r.headers["location"]
    assert client.post("/vault/adopt", data={"file": "../x"}).status_code == 400
    r = client.get("/setup")
    assert r.status_code == 200 and "All seed files present" in r.text
    # seed on a bare vault
    import subprocess
    subprocess.run(["git", "-C", str(vault_dir), "rm", "-q", "sites.yaml"], check=True)
    subprocess.run(["git", "-C", str(vault_dir), "-c", "user.name=t", "-c", "user.email=t@l", "commit", "-q", "-m", "rm"], check=True)
    assert "sites.yaml" in client.get("/").text  # first-run banner
    r = client.post("/setup/seed", follow_redirects=True)
    assert r.status_code == 200 and (vault_dir / "sites.yaml").exists()
    assert client.get("/healthz").json() == {"ok": True}
    assert client.get("/note/Index").status_code == 200
    assert client.get("/note/Demo 5in - Kestrel", follow_redirects=False).status_code == 303
    assert client.get("/note/zzz").status_code == 404
    for gone in ("/phase2/firmware", "/classic/phase2/firmware", "/api/phase2"):  # placeholder pages removed
        assert client.get(gone).status_code == 404
    assert client.get("/login", follow_redirects=False).status_code == 303  # no token configured
    assert client.get("/qr/nope/x.svg").status_code == 404
    assert client.get("/qr?kind=battery").status_code == 200
    assert client.post("/shopping/recheck").status_code == 400  # disabled by default


def test_drone_tabs_and_edits(client, vault_dir):
    r = client.get("/drone/demo-5in?tab=config&a=2026-01-10_180500.txt&b=2026-01-10_183000.txt")
    assert r.status_code == 200 and "41 changes" in r.text and "+ set failsafe_procedure = GPS-RESCUE" in r.text
    assert client.get("/drone/demo-5in?tab=bogus").status_code == 200
    assert client.get("/drone/nope").status_code == 404
    r = client.get("/drone/demo-5in/diff?a=2026-01-10_180500.txt&b=2026-01-10_183000.txt", headers={"HX-Request": "true"})
    assert r.status_code == 200 and 'id="diff"' in r.text
    r = client.get("/drone/demo-5in/config/2026-01-10_183000.txt?download=1")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert client.get("/drone/demo-5in/config/nope.txt").status_code == 404
    # issues via htmx fragment and plain form
    r = client.post("/drone/demo-5in/issues/toggle", data={"index": "0"}, headers={"HX-Request": "true"})
    assert r.status_code == 200 and 'id="issues"' in r.text and "checked" in r.text
    r = client.post("/drone/demo-5in/issues/add", data={"text": "new issue from web"}, follow_redirects=False)
    assert r.status_code == 303
    assert "- [ ] new issue from web" in (vault_dir / "Demo 5in - Kestrel.md").read_text()
    r = client.post("/drone/demo-5in/issues/add", data={"text": "again"}, headers={"HX-Request": "true"})
    assert r.status_code == 200 and "again" in r.text
    r = client.post("/drone/demo-5in/changelog", data={"text": "web log"}, headers={"HX-Request": "true"})
    assert r.status_code == 200 and "web log" in r.text
    assert client.post("/drone/demo-5in/changelog", data={"text": "  "}).status_code == 400
    r = client.post("/drone/demo-5in/changelog", data={"text": "plain"}, follow_redirects=False)
    assert r.status_code == 303
    # checklists
    r = client.post("/drone/demo-10in/checklist/toggle", data={"which": "commissioning", "index": "0"}, headers={"HX-Request": "true"})
    assert r.status_code == 200 and "1/7" in r.text
    assert client.post("/drone/demo-10in/checklist/toggle", data={"which": "preflight", "index": "0"}, follow_redirects=False).status_code == 303
    assert client.post("/drone/demo-10in/checklist/add", data={"which": "preflight", "text": "x"}, headers={"HX-Request": "true"}).status_code == 200
    assert client.post("/drone/demo-10in/checklist/add", data={"which": "preflight", "text": "y"}, follow_redirects=False).status_code == 303
    assert client.post("/drone/demo-10in/checklist/reset", headers={"HX-Request": "true"}).status_code == 200
    assert client.post("/drone/demo-10in/checklist/reset", follow_redirects=False).status_code == 303
    assert "not flight-ready" in client.get("/").text
    # remap
    r = client.post("/drone/demo-5in/remap", data={"snap": "2026-01-10_183000.txt", "target_board": "NEWB", "uarts": "UART1,UART2,UART3",
                                                     "rx": "UART2", "msp": "UART1", "gps": "UART3"})
    assert r.status_code == 200 and "serial UART2 64" in r.text
    r = client.post("/drone/demo-5in/remap", data={"snap": "2026-01-10_183000.txt", "target_board": "NEWB", "uarts": "UART1", "download": "1"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    # photos & files
    r = client.post("/drone/demo-5in/photos", files={"photo": ("bench.jpg", b"\xff\xd8\xff", "image/jpeg")}, data={"repair": "R-0001", "caption": "cap"}, follow_redirects=False)
    assert r.status_code == 303
    name = re.search(r"photos/demo-5in/([^&]+)", r.headers["location"]).group(1)
    assert client.get(f"/photos/demo-5in/{name}").status_code == 200
    assert client.get("/photos/demo-5in/nope.jpg").status_code == 404
    assert client.post("/drone/demo-5in/photos", data={"caption": "no file"}).status_code == 400
    assert client.get("/drone/demo-5in?tab=files").status_code == 200
    assert client.get("/drone/demo-5in/files/0").status_code == 404
    # component settings from drone page
    r = client.post("/drone/demo-5in/components/d5-esc-4in1", data={"new_key": "firmware", "new_value": "AM32 2.22"}, follow_redirects=False)
    assert r.status_code == 303
    assert "firmware: AM32 2.22" in (vault_dir / "parts.yaml").read_text()
    assert "AM32 2.22" in client.get("/drone/demo-5in?tab=config").text


def test_repairs_routes(client, vault_dir):
    assert client.get("/repairs?status=waiting_parts&drone=demo-5in").status_code == 200
    r = client.post("/repairs", data={"drone": "demo-3in", "title": "Bent prop guard", "status": "open", "symptoms": "s",
                                      "parts": ["d3-spare-frame", "d3-props"], "flight": "flights/demo-3in/x"}, follow_redirects=False)
    assert r.status_code == 303 and "/repairs/R-0002" in r.headers["location"]
    body = (vault_dir / "repairs" / "R-0002.md").read_text()
    assert "parts: [d3-spare-frame, d3-props]" in body and "opened from flight" in body
    assert client.get("/repairs/R-0002").status_code == 200
    assert client.post("/repairs/R-0002/status", data={"status": "repairing"}, follow_redirects=False).status_code == 303
    r = client.post("/repairs/R-0002/log", data={"text": "soldered"}, headers={"HX-Request": "true"})
    assert r.status_code == 200 and "soldered" in r.text
    assert client.post("/repairs/R-0002/log", data={"text": "plain"}, follow_redirects=False).status_code == 303
    r = client.post("/repairs/R-0002/measure", data={"label": "5V", "value": "4.98", "unit": "V"}, headers={"HX-Request": "true"})
    assert r.status_code == 200 and "5V = 4.98 V" in r.text
    assert client.post("/repairs/R-0002/measure", data={"label": "x", "value": "1"}, follow_redirects=False).status_code == 303
    assert client.post("/repairs/R-0002/parts", data={"part": "d5-props"}, follow_redirects=False).status_code == 303
    assert client.post("/repairs/R-0002/parts", data={"part": "d5-props", "unlink": "1"}, follow_redirects=False).status_code == 303
    assert client.post("/repairs/R-0002/parts", data={"part": ""}).status_code == 400
    assert client.post("/repairs/R-0002/title", data={"title": "Bent guard"}, follow_redirects=False).status_code == 303
    assert "Bent guard" in client.get("/repairs").text
    assert client.get("/repairs/R-0009").status_code == 404
    assert client.post("/repairs", data={"drone": "demo-3in", "title": ""}).status_code == 400
    # parts page with a dangling repair reference
    (vault_dir / "parts.yaml").write_text((vault_dir / "parts.yaml").read_text().replace("repair: R-0001\n  status: wishlist\n  vendor: Example Parts", "repair: R-0099\n  status: wishlist\n  vendor: Example Parts"))
    assert client.get("/parts/mcu-stm32f722").status_code == 200


def test_parts_routes(client, vault_dir):
    assert client.get("/parts?status=installed&category=fc&drone=demo-5in&q=f722").status_code == 200
    assert client.get("/parts?drone=spares").status_code == 200
    assert client.get("/parts/new?drone=demo-5in&repair=R-0001").status_code == 200
    r = client.post("/parts", data={"name": "Gemfan 51466", "category": "prop", "qty": "2", "status": "ordered", "for_drone": "demo-5in",
                                    "price": "4.99", "tracking": "1Z999AA10123456784"}, follow_redirects=False)
    assert r.status_code == 303 and "/parts/gemfan-51466" in r.headers["location"]
    assert "ups.com" in client.get("/parts/gemfan-51466").text
    assert client.get("/parts/gemfan-51466?edit=1").status_code == 200
    assert client.post("/parts/gemfan-51466", data={"name": "Gemfan 51466 x", "price": "5", "notes": "n"}, follow_redirects=False).status_code == 303
    assert "On order" in client.get("/").text and "Gemfan 51466" in client.get("/shopping").text
    assert client.post("/parts/gemfan-51466/receive", data={"next": "/shopping"}, follow_redirects=False).headers["location"].startswith("/shopping")
    assert client.post("/parts/gemfan-51466/install", data={"drone": "demo-5in", "note": "fresh"}, follow_redirects=False).status_code == 303
    assert client.post("/parts/gemfan-51466/install", data={"drone": ""}).status_code == 400
    assert client.post("/parts/gemfan-51466/move", data={"to": "spares"}, follow_redirects=False).status_code == 303
    assert client.post("/parts/gemfan-51466/components", data={"new_key": "pitch", "new_value": "4.6", "comp_x": "1"}, follow_redirects=False).status_code == 303
    assert client.get("/parts/nope").status_code == 404
    assert client.get("/spend").status_code == 200
    assert client.post("/parts", data={"name": "Gemfan 51466"}).status_code == 400
    # validation errors surface on the parts page when the file is hand-broken
    (vault_dir / "parts.yaml").write_text((vault_dir / "parts.yaml").read_text().replace("status: installed\n  url: https://shop.example/frames/five-inch", "status: bogus\n  url: https://shop.example/frames/five-inch"))
    assert "validation" in client.get("/parts").text


def test_batteries_routes(client, vault_dir):
    assert client.get("/batteries?status=active&drone=demo-5in").status_code == 200
    r = client.post("/batteries", data={"id": "6S-1100-Z", "cells": "6", "capacity_mah": "1100", "chemistry": "lihv", "drones": "demo-5in"}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/b/6S-1100-Z", follow_redirects=False).status_code == 303
    assert client.get("/batteries/6S-1100-Z?edit=1").status_code == 200
    assert client.post("/batteries/6S-1100-Z/ir", data={"cells": "3.1, 3.0 3.2;3.1 3.0 3.1"}, follow_redirects=False).status_code == 303
    assert client.post("/batteries/6S-1100-Z/ir", data={"cells": "a b c"}).status_code == 400
    assert client.post("/batteries/6S-1100-Z/ir", data={"cells": "1 2"}).status_code == 400
    assert client.post("/batteries/6S-1100-Z/status", data={"status": "retired"}, follow_redirects=False).status_code == 303
    assert client.post("/batteries/6S-1100-Z/event", data={"event": "charged", "next": "/batteries"}, follow_redirects=False).status_code == 303
    assert client.post("/batteries/6S-1100-Z/edit", data={"brand": "B", "cycles": "7"}, follow_redirects=False).status_code == 303
    r = client.get("/batteries/6S-1100-Z")
    assert r.status_code == 200 and "retired" in r.text and "3.2" in r.text
    assert client.get("/batteries/nope").status_code == 404
    assert client.get("/drone/demo-5in?tab=batteries").status_code == 200


def test_flights_and_sites_routes(client, vault_dir):
    assert client.get("/flights/new?drone=demo-5in&battery=6S-1300-A").status_code == 200
    r = client.post("/flights", data={"drone": "demo-5in", "battery": "6S-1300-A", "site": "home-field", "minutes": "4", "outcome": "crash",
                                      "notes": "tree", "dvr": "dvr/clip1.mp4"},
                    files={"blackbox": ("log.bbl", b"BBL", "application/octet-stream"), "edgetx_log": ("", b"", "text/csv")}, follow_redirects=False)
    from urllib.parse import unquote
    assert r.status_code == 303 and "open a repair ticket" in unquote(r.headers["location"])
    loc = r.headers["location"].split("?")[0]
    r = client.get(loc)
    assert r.status_code == 200 and "Open repair ticket" in r.text and "log.bbl" in r.text and "DVR: dvr/clip1.mp4" in r.text
    assert client.get(loc + "/log.bbl").status_code == 200
    assert client.get(loc + "/nope").status_code == 404
    assert client.get("/flights?drone=demo-5in").status_code == 200 and client.get("/drone/demo-5in?tab=flights").status_code == 200
    assert client.post("/flights", data={"drone": "demo-5in", "minutes": "x", "outcome": "ok"}).status_code == 400
    assert client.get("/flights/demo-5in/nope").status_code == 404
    # sites
    assert client.post("/sites", data={"name": "Big Field", "lat": "1", "lon": "2", "rules": "r"}, follow_redirects=False).status_code == 303
    assert client.get("/sites?edit=big-field").status_code == 200
    assert client.post("/sites/big-field", data={"name": "Big Field 2", "notes": "n"}, follow_redirects=False).status_code == 303
    assert "Big Field 2" in client.get("/sites").text
    assert client.post("/sites", data={"name": ""}).status_code == 400


def test_api_routes(client, vault_dir):
    j = client.get("/api/fleet").json()
    assert [d["key"] for d in j["drones"]] == ["demo-3in", "demo-5in", "demo-10in", "demo-whoop"]
    assert j["drones"][1]["grounded"] and j["drones"][1]["firmware"] == "2025.12.1"
    d = client.get("/api/drones/demo-5in").json()
    assert d["config"]["failsafe_procedure"] == "GPS-RESCUE" and d["bom"]["installed"]
    assert client.get("/api/drones/nope").status_code == 404
    assert client.get("/api/lint/demo-5in").json()[0]["check"]
    assert client.get("/api/lint/demo-whoop").status_code == 404
    assert client.get("/api/parts?status=wishlist&drone=demo-5in").json()
    assert client.get("/api/batteries").json()[0]["id"] == "6S-1300-A"
    assert client.get("/api/repairs?status=waiting_parts&drone=demo-5in").json()[0]["id"] == "R-0001"
    assert client.get("/api/repairs/R-0001").json()["log"][0]["date"] == "2026-01-12"
    assert client.get("/api/flights").json() == [] and client.get("/api/sites").json()[0]["id"] == "home-field"
    # writes
    r = client.post("/api/repairs", json={"drone": "demo-10in", "title": "ESC smoke", "parts": "d10-esc-4in1, spare-esc-singles", "symptoms": "magic smoke"})
    assert r.status_code == 200 and r.json()["id"] == "R-0002"
    assert client.post("/api/repairs/R-0002/status", json={"status": "diagnosing"}).json()["ok"]
    assert client.post("/api/repairs/R-0002/measure", json={"label": "Vbat", "value": "22.1", "unit": "V"}).json()["ok"]
    assert client.post("/api/repairs/R-0002/log", json={"text": "x"}).json()["ok"]
    assert client.post("/api/repairs/R-0002/log", json={"text": ""}).status_code == 400
    r = client.post("/api/parts", json={"name": "API Part", "category": "other", "status": "ordered", "for_drone": "demo-10in", "price": 9.5})
    pid = r.json()["id"]
    assert client.post(f"/api/parts/{pid}", json={"notes": "edited via api"}).json()["ok"]
    assert client.post(f"/api/parts/{pid}/receive").json()["status"] == "in_stock"
    assert client.post(f"/api/parts/{pid}/install", json={"drone": "demo-10in"}).json()["status"] == "installed"
    assert client.post(f"/api/parts/{pid}/move", json={"to": "spares"}).json()["ok"]
    assert client.post(f"/api/parts/{pid}/components", json={"components": {"firmware": "1.0"}}).json()["ok"]
    assert client.post(f"/api/parts/{pid}/components", json={"model": "Z"}).json()["ok"]
    assert client.post("/api/batteries", json={"id": "4S-1500-API", "cells": 4, "capacity_mah": 1500, "drones": ["demo-3in"]}).json()["ok"]
    assert client.post("/api/batteries/4S-1500-API/ir", json={"cells": [5, 5, 5, 5]}).json()["ok"]
    assert client.post("/api/batteries/4S-1500-API/ir", json={"cells": "5 5 5 5"}).json()["ok"]
    assert client.post("/api/batteries/4S-1500-API/ir", json={"cells": "a"}).status_code == 400
    assert client.post("/api/batteries/4S-1500-API/status", json={"status": "storage"}).json()["ok"]
    assert client.post("/api/batteries/4S-1500-API/event", json={"event": "storage"}).json()["ok"]
    r = client.post("/api/flights", json={"drone": "demo-3in", "battery": "4S-1500-API", "duration_s": 300, "outcome": "ok"})
    assert r.status_code == 200 and "repair_url" not in r.json()
    assert client.post("/api/drones/demo-10in/changelog", json={"text": "api log"}).json()["line"].endswith("api log")
    assert client.post("/api/drones/demo-10in/issues", json={"text": "api issue"}).json()["ok"]
    assert client.post("/api/drones/demo-10in/issues/0/toggle").json()["done"] is True
    assert client.post("/api/drones/demo-10in/checklist/preflight/0/toggle").json()["ok"]
    assert client.post("/api/sites", json={"name": "API Site"}).json()["id"] == "api-site"
    j = client.post("/api/snapshot", json={"note": "api"}).json()
    client.app.state.ctx.runner.wait(client.app.state.ctx.runner.get(j["job"]), 10)
    assert client.get(f"/api/snapshot/{j['job']}").json()["drone"] == "demo-5in"
    assert client.get("/api/snapshot/nope").status_code == 404
    assert client.get("/api/search?q=smoke").json()
    # json error shapes
    r = client.post("/api/repairs", json={"drone": "zzz", "title": "x"})
    assert r.status_code == 400 and "error" in r.json()
    assert client.get("/api/nope").status_code == 404 and "error" in client.get("/api/nope").json()
    assert client.post("/api/repairs", content=b"{bad", headers={"content-type": "application/json"}).status_code == 400


def test_snapshot_page_and_usb(client):
    assert client.get("/snapshot").status_code == 200
    assert client.get("/snapshot/usb", headers={"HX-Request": "true"}).status_code == 200
    assert client.get("/snapshot/job/nope").status_code == 404
    r = client.post("/snapshot/run", data={"note": "x"}, follow_redirects=False)
    assert r.status_code == 303
    job_id = r.headers["location"].rsplit("/", 1)[1]
    runner = client.app.state.ctx.runner
    runner.wait(runner.get(job_id), 10)
    assert "detected" in client.get(f"/snapshot/job/{job_id}").text
    # a second start while running returns the same job
    from app.snapshot import SnapshotRunner
    from tests.conftest import STUBS
    rr = SnapshotRunner(STUBS / "fleet_sleep.sh", timeout=1)
    a = rr.start()
    assert rr.start() is a
    rr.wait(a, 10)
    missing = SnapshotRunner(STUBS / "nope.sh", timeout=1)
    j = missing.wait(missing.start(), 5)
    assert j.returncode == -1 and "cannot run" in j.parsed()["message"]
    assert not missing.tool_ok
