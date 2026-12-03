# FPV Fleet Manager

A self-hosted web app for keeping track of a small fleet of FPV drones: per-drone notes, Betaflight
config history with diffs and lint, repairs, parts and orders, batteries, flights, flying sites,
checklists, reference docs and QR labels. It also has a JSON API and an optional MCP server.

**Your files stay the source of truth.** The app works on a *vault*: a plain directory of Markdown
notes and YAML files, ideally a git repository (it works well as an Obsidian vault). Every change
the app makes is a small edit to one of those files followed by exactly one git commit. It refuses
(HTTP 409) to write to a file that has uncommitted changes, so an edit you are making elsewhere is
never overwritten. SQLite is only a rebuildable search cache.

**The app never talks to a flight controller.** Config snapshots are read in your browser over
Web Serial (read-only: `version` + `diff all`), pasted in, or produced by an optional host tool.

**The built-in pages are the whole UI.** Everything below is done in the server-rendered pages that
ship in this repository; nothing else needs to be built or installed. Blackbox log analysis is the
one thing the app does not do itself: the pages link to the hosted
[PIDtuna](https://manwe-777.github.io/pid-tuna/) for that (see [Blackbox analysis](#blackbox-analysis)).

Stack: Python 3.13+ · FastAPI · Jinja2 + htmx (vendored) · SQLite FTS5 · ruamel.yaml · markdown-it-py.
No Node build, no CDN, no telemetry.

## Quick start

```bash
git clone <this repository> fleet-app && cd fleet-app
python3 -m venv .venv && .venv/bin/pip install -e .      # or, with uv:  uv sync

# try it on the invented example fleet
cp -r examples/vault ~/fleet-vault
git -C ~/fleet-vault init -q && git -C ~/fleet-vault add -A && git -C ~/fleet-vault commit -q -m "example vault"

FLEET_VAULT=~/fleet-vault .venv/bin/python -m app        # http://127.0.0.1:8787
```

`FLEET_VAULT` is required. Without it the app prints one line saying so and exits.
To start from nothing, point it at an empty directory (run `git init` in it first) and add a
`fleet.json` as described under [Vault layout](#vault-layout); the dashboard tells you what is missing.

**pip or uv.** Both are supported and both leave you with `.venv/`, so every command in this README
works either way. `pip install -e .` takes the newest releases that `pyproject.toml` allows.
[`uv sync`](https://docs.astral.sh/uv/) installs exactly the versions recorded in `uv.lock`, the ones
the test suite last ran with:

```bash
uv sync                  # the app
uv sync --extra mcp      # + the MCP server
uv sync --extra test     # + what the tests need (includes the MCP packages)
```

After changing dependencies in `pyproject.toml`, run `uv lock` and commit the new `uv.lock`.

## Configuration

Everything is configured with environment variables.

| Variable | Default | Meaning |
|---|---|---|
| `FLEET_VAULT` | *(required)* | The vault directory. |
| `FLEET_HOST` | `127.0.0.1` | Address to listen on. Anything other than loopback needs `FLEET_TOKEN` or `FLEET_ALLOW_NO_TOKEN=1`. |
| `FLEET_PORT` | `8787` | Port. |
| `FLEET_TOKEN` | unset | If set, pages need a login and the API needs `Authorization: Bearer <token>` or `X-Fleet-Token`. |
| `FLEET_ALLOW_NO_TOKEN` | unset | `1` = serve a network address **without** a login. Anyone who can reach the port can read and edit the vault. |
| `FLEET_ALLOWED_HOSTS` | unset (any) | Comma-separated host names / IPs the app answers to (`fleet.lan,192.168.1.20`). Recommended when you run without a token: it blocks DNS-rebinding. |
| `FLEET_BASE_URL` | request URL | Public URL of the app: baked into QR labels and accepted as an `Origin` (set it behind a reverse proxy). |
| `FLEET_DB` | `~/.cache/fleet-app/index.sqlite` | Search cache. Delete it any time. |
| `FLEET_SSL_CERT`, `FLEET_SSL_KEY` | unset | Serve HTTPS with this certificate and key (see [HTTPS](#https-and-web-serial)). |
| `FLEET_UI_DIR` | unset | Not needed. Directory of a separately built single-page UI to serve at `/` instead of the built-in pages (see [Optional SPA](#optional-single-page-ui)). |
| `FLEET_TOOL` | unset | Optional host snapshot command (see [Config snapshots](#config-snapshots)). Unset = the button is hidden. |
| `FLEET_SNAPSHOT_TIMEOUT` | `90` | Seconds before a hung `FLEET_TOOL` run is killed. |
| `FLEET_STOCK_SCRIPT` | unset | Optional host script behind the "Re-check stock" button on the Orders page. Never run automatically. |

The MCP server and the certificate helper have their own variables: see [MCP server](#mcp-server)
and [HTTPS](#https-and-web-serial).

### Serving more than your own computer

By default only the computer the app runs on can reach it. To use it from a phone or another PC:

```bash
# with a login (recommended)
FLEET_HOST=0.0.0.0 FLEET_TOKEN="$(openssl rand -hex 24)" FLEET_VAULT=~/fleet-vault python -m app

# or, on a network you fully trust, with no login at all
FLEET_HOST=0.0.0.0 FLEET_ALLOW_NO_TOKEN=1 FLEET_VAULT=~/fleet-vault python -m app
```

The app refuses to start on a network address with neither. Read [SECURITY.md](SECURITY.md) before
choosing the second form. In both modes, state-changing requests from other websites are refused
(the `Origin` check does not depend on the token).

### HTTPS and Web Serial

Browsers only allow Web Serial ("Read config from USB") on `https://` or `localhost`. For use from
another computer, create a certificate and point the app at it:

```bash
scripts/make-cert.sh                      # local CA + server cert in ~/.config/fleet-app/tls (FLEET_TLS_DIR to change)
FLEET_SSL_CERT=~/.config/fleet-app/tls/server.crt FLEET_SSL_KEY=~/.config/fleet-app/tls/server.key python -m app
```

Import `ca.crt` as a trusted authority on your devices, or accept the browser warning once.
`make-cert.sh` puts the host's names and addresses into the certificate; pass extra ones as arguments.

## Vault layout

Only `fleet.json` is needed to begin; everything else is created as you use the app.
[`examples/vault`](examples/) shows all of it with invented data.

```
fleet.json                     the drones (see below)
<Note>.md                      one Markdown note per drone, plus any other notes
Index.md                       optional; may hold the fleet-wide switch standard table
parts.yaml                     parts, spares, orders, wishlist
batteries.yaml  sites.yaml     packs and flying sites (Setup can create these empty)
configs/<drone>/<stamp>.txt    Betaflight `version` + `diff all` dumps, <stamp> = YYYY-MM-DD_HHMMSS
repairs/R-0001.md              repair tickets: YAML front matter + Markdown body
flights/<drone>/<stamp>-<slug>/flight.yaml (+ attached logs)
checklists/<drone>.yaml        commissioning and pre-flight checklists
photos/<drone>/…               uploaded photos; photo-captions/<drone>.json
docs/parts/<part-id>/… docs/drones/<drone>/…   reference docs + a docs.yaml metadata list each
tunes/<drone>/<stamp>.json     tuning sessions saved through the API; listed read-only on the drone page
radio-backups/<date>/…         listed on the dashboard, never modified
```

### fleet.json

A JSON object: drone key → properties. The key is used in URLs and directory names, so it may only
contain letters, digits, `.`, `_` and `-`.

```json
{
  "demo-5in":   {"name": "Demo 5\" — Kestrel", "board_name": "MATEKF722SE", "craft_name": "Kestrel", "note": "Demo 5in - Kestrel.md"},
  "demo-whoop": {"name": "Demo whoop", "note": "Demo whoop.md"}
}
```

| Field | Required | Meaning |
|---|---|---|
| `name` | no (defaults to the key) | Display name. |
| `note` | no (defaults to `<key>.md`) | File name of the drone's note inside the vault. |
| `board_name`, `craft_name` | no | Used to recognise which drone a config dump belongs to: `craft_name` first, then `board_name`. |
| `files` | no | Extra files to list on the drone's Files tab: `[{"label": "wiring", "path": "~/quads/wiring.pdf"}]`. |

A missing `fleet.json` is shown as an empty fleet; an invalid one is reported with the reason.

### Drone notes

Ordinary Markdown. The app reads the whole note and edits only these parts, one line at a time:

- `## Open issues`: checkbox items (`- [ ] text` / `- [x] text`).
- `## Changelog`: dated bullets, newest first (`- **2026-01-10** text`). Snapshot imports add a
  block with the changed config lines indented beneath.
- `## Ports` (optional): bullets such as `- UART1: receiver`, shown next to the decoded serial config.

Every other section is left byte-for-byte as you wrote it. `[[Wikilinks]]` between notes work.

`Index.md` may contain a table under the heading `## Fleet-wide standard switches`, with rows like
`| CH5 / AUX1 | ARM | notes |`. The config lint then flags drones whose switches differ from it.

### parts.yaml

A YAML list. Comments and ordering are preserved when the app edits it.

```yaml
- id: d5-esc-4in1                 # unique slug
  name: 50 A 4-in-1 ESC
  category: esc                   # fc esc motor prop frame vtx camera antenna rx gps pdb cap wire chip battery radio charger tool other
  status: installed               # wishlist | ordered | in_stock | installed | damaged | used | returned
  drone: demo-5in                 # installed on / earmarked for this drone (optional)
  # for_drone: demo-5in           # wanted for this drone (wishlist / ordered)
  qty: 1                          # optional
  vendor: Example Hobby           # optional
  url: https://shop.example/esc   # optional; http(s) only
  price: 64.99                    # optional, each
  ordered: 2026-01-12             # optional dates: ordered, eta, received, bought
  tracking: 1Z999AA10123456784    # optional; linked to the carrier when the pattern is recognised
  order: A-123                    # optional order number
  repair: R-0001                  # optional link to a repair ticket
  notes: free text                # optional
  components: {firmware: AM32 2.18, timing: 15}     # optional free-form settings (never store bind phrases)
  history: [{date: 2026-01-10, from: spares, to: demo-5in, note: installed}]   # written by the app on moves
```

### batteries.yaml and sites.yaml

```yaml
# batteries.yaml
- id: 6S-1300-A                   # the label written on the pack
  cells: 6
  capacity_mah: 1300
  chemistry: lipo                 # lipo | lihv | liion
  status: active                  # active | storage | retired | damaged
  drones: [demo-5in]
  cycles: 12                      # bumped by flight logs
  ir_mohm: [{date: 2026-01-11, cells: [3.1, 3.0, 3.2, 3.1, 3.0, 3.1]}]
  events: [{date: 2026-01-11, event: charged}]     # charged | storage | flown | discharged

# sites.yaml
- id: home-field
  name: Home field
  lat: 0.0
  lon: 0.0
  rules: free text
  permit: free text
  last_flown: 2026-01-11
```

### Repair tickets

`repairs/R-NNNN.md`: front matter (`id`, `drone`, `title`, `status`, `opened`, `closed`, `parts`)
and a body with `## Symptoms`, `## Measurements`, `## Log`, `## Resolution`. Status is one of
`open`, `diagnosing`, `waiting_parts`, `repairing`, `testing`, `closed`, `wontfix`. A drone with an
open ticket is shown as grounded.

## Config snapshots

A snapshot is the text of `version` followed by `diff all` from the Betaflight CLI, stored as
`configs/<drone>/<YYYY-MM-DD_HHMMSS>.txt`. When one is saved, the changed lines since the previous
snapshot are logged in the drone's changelog; an unchanged dump is not saved again.

Three ways to take one, all on the Snapshot page:

1. **Read config from USB** (Chrome or Edge, Web Serial): plug the quad into the computer you are
   browsing from. The page sends `#`, `version`, `diff all`, `exit` and nothing else.
2. **Paste** the CLI output.
3. **Host tool** (optional, `FLEET_TOOL`): a command of your own on the server, run as
   `<tool> snapshot [--note TEXT] [--port /dev/ttyACM0]`. It must save the dump into the vault itself
   and print `<drone-key> (<craft>) saved <path>`, then `first snapshot` or `<N> line(s) changed`,
   then the changed lines prefixed with `- ` / `+ `. The app only runs it and shows the output.
   Unset, the button is hidden and nothing else is affected.

The decoded names for serial functions, modes and adjustments come from lookup tables that are
**unverified** against the Betaflight sources (see the caveat at the top of `app/bfparse.py`). The raw
numbers are always shown next to them.

## Reference docs

Pinouts, wiring diagrams, schematics, manuals and datasheets are attached to the part they describe
(on the part's page) or to a drone as a whole (on the drone's **Docs** tab). A drone's Docs tab and
its overview show the docs of every part assigned to it, grouped by part, flight controller first,
followed by the drone's own. Each doc has a type, a caption, an optional source URL and a revision
note (which hardware revision it was drawn for, and whether you checked it on your board); the list
can be narrowed to one type. Images are shown as thumbnails, PDFs and text files as links.

Accepted files: png, jpg, gif, webp, avif, pdf, txt and md, 25 MB each. Every upload and every
delete is one commit in the vault, so a deleted doc stays in the vault's git history. The files live
in `docs/parts/<part-id>/` and `docs/drones/<drone>/` next to a `docs.yaml` that holds the metadata.
Because a part's docs belong to the part, they follow it when it moves to another drone.

## Blackbox analysis

The app stores blackbox logs you attach to a flight, but it does not analyse them. For that, the
navigation bar, every drone page and every flight with a log carry a **Blackbox analysis** link to
[PIDtuna by Manwe-777](https://manwe-777.github.io/pid-tuna/), a separate app hosted by its author.
It opens in a new tab. The analysis runs in your browser there: you pick the `.bbl` / `.bfl` file
from your disk and it is not uploaded. Nothing from the vault is sent along, and the app loads no
code from that site.

The PID, filter and rate values of a drone's latest config snapshot are on its **Config** tab.
Tuning sessions stored in `tunes/<drone>/` (written through `POST /api/drones/{key}/tunes`) are
listed read-only on the drone's **Tunes** tab.

## JSON API

Same token as the web UI; JSON in and out; errors as `{"error": …, "status": …}` with 400/404/409.
An OpenAPI description is at `/api/docs`.

```
GET  /api/fleet                 GET /api/drones/{key}      GET /api/lint/{key}     GET /api/search?q=
GET  /api/parts  /api/batteries /api/repairs /api/repairs/{id} /api/flights /api/sites
POST /api/repairs {drone,title,status?,parts?,symptoms?,log?}
POST /api/repairs/{id}/log {text}      /status {status}      /measure {label,value,unit}
POST /api/parts {name,category,status,drone|for_drone,price,...}
POST /api/parts/{id} {name,category,qty,status,drone,for_drone,repair,vendor,url,price,ordered,eta,received,bought,tracking,order,notes,components}
POST /api/parts/{id}/receive  /install {drone,note}  /move {to,note}  /components {…}
POST /api/flights {drone,battery?,minutes|duration_s,site?,outcome,notes?}   → repair_url when outcome≠ok
POST /api/batteries {id,cells,capacity_mah,...}   /api/batteries/{id}/ir {cells:[…]}  /status  /event
POST /api/drones/{key}/changelog {text}   /issues {text}   /issues/{i}/toggle   /checklist/{which}/{i}/toggle
POST /api/sites {name,...}     POST /api/snapshot/import {text,drone?,note?}
POST /api/snapshot {note}      GET /api/snapshot/{job}          (only with FLEET_TOOL)
GET  /api/parts/{id}/docs?type=          list a part's reference docs (pinout, wiring, schematic, manual, datasheet, photo, other)
GET  /api/drones/{key}/docs?type=        {drone: [...], parts: [{id, name, category, status, docs}]}
POST /api/{parts|drones}/{id}/docs       multipart: file (png/jpg/webp/gif/avif/pdf/txt/md, 25 MB), type, caption, source_url, revision_note
GET  /api/{parts|drones}/{id}/docs/{doc}       metadata        …/{doc}/file   the file itself
POST /api/{parts|drones}/{id}/docs/{doc}/delete   (or DELETE …/docs/{doc})
GET  /api/drones/{key}/tunes             saved tuning sessions (file names)      …/tunes/{file}   one session
POST /api/drones/{key}/tunes             save a session (JSON, version 1; needs a git-backed vault)
```

Scripts and other non-browser clients need no special headers. A request that carries an `Origin`
header must carry the app's own origin (or `FLEET_BASE_URL`), otherwise it is refused with 403.

## MCP server

`app/mcp_server.py` exposes the API as tools for an AI assistant (stdio transport). It is optional:

```bash
.venv/bin/pip install -e '.[mcp]'                 # or: uv sync --extra mcp
FLEET_URL=http://127.0.0.1:8787 .venv/bin/python -m app.mcp_server
```

| Variable | Default | Meaning |
|---|---|---|
| `FLEET_URL` | `https://127.0.0.1:8787` | Where the app is. Use `http://…` when you run it without TLS. |
| `FLEET_CA` | `~/.config/fleet-app/tls/ca.crt` | CA file used to verify HTTPS. `0` disables verification. |
| `FLEET_TOKEN` | unset | The app's token, if it has one. Sent as `Authorization: Bearer`. |
| `FLEET_MCP_INSTRUCTIONS_FILE` | unset | A text file with your own instructions for the model (who you are, house rules). Appended to the built-in ones. |
| `FLEET_MCP_INSTRUCTIONS_MODE` | `append` | `replace` = use only your file. |
| `FLEET_MCP_UPLOAD_DIR` | unset | The one directory `add_doc` may read local files from. Unset, local paths are refused and the tool takes `content_base64` only. |

There is no tool that writes to a flight controller, and none that reads arbitrary files.

## Optional single-page UI

You do not need this. The built-in pages are the default and cover everything the app does; leave
`FLEET_UI_DIR` unset and they are served at `/`.

The variable is still supported for anyone who wants to put a front end of their own on top of the
JSON API: `FLEET_UI_DIR` may point at the build output of a separate single-page UI (a directory with
`index.html` and an `assets/` folder). It is then served at `/`, talks to `/api/*`, and the built-in
pages remain available under `/classic/`.

The single-page UI this app was once run with embedded a blackbox analyser based on
[PIDtuna](https://github.com/Manwe-777/pid-tuna) by Manwe-777 (AGPL-3.0), and wrote the tuning-session
format that `app/tunes.py` validates. It was never part of this repository, and none of its code is
in the built-in pages: they link to the hosted PIDtuna instead (see [Blackbox analysis](#blackbox-analysis)).

## Deploy

**systemd (user unit).** `deploy/fleet-app.service` is a template: edit the paths, choose a token or
the explicit opt-out if you set `FLEET_HOST`, then

```bash
mkdir -p ~/.config/systemd/user && cp deploy/fleet-app.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now fleet-app
loginctl enable-linger $USER                     # keep it running after logout
journalctl --user -u fleet-app -f
```

**Docker.** `Dockerfile` and `compose.yaml` run the app as an unprivileged user with your vault
mounted at `/vault`. Compose needs `FLEET_VAULT` and either `FLEET_TOKEN` or `FLEET_ALLOW_NO_TOKEN=1`,
and publishes the port on the host's loopback unless you change it:

```bash
FLEET_VAULT=~/fleet-vault FLEET_TOKEN=change-me FLEET_UID=$(id -u) FLEET_GID=$(id -g) docker compose up -d
```

Without compose, the comment at the top of the `Dockerfile` has the equivalent `docker run` line. The
image listens on `0.0.0.0` inside the container, so it exits with a one-line message unless it gets
`FLEET_TOKEN` or `FLEET_ALLOW_NO_TOKEN=1`. Its health check is `python -m app.healthcheck`, a
standard-library `GET /healthz` that also works outside Docker (exit status 0 = healthy). The image is
built with pip from `pyproject.toml`; it does not use `uv.lock`.

## Development

```bash
.venv/bin/pip install -e '.[test]'                # or: uv sync --extra test
.venv/bin/python -m pytest -q --cov=app.vault --cov=app.bfparse --cov-fail-under=85
.venv/bin/python scripts/smoke.py          # real server on a random loopback port, curl
.venv/bin/python scripts/mcp_smoke.py      # real MCP client → MCP server → app over HTTPS (needs openssl)
```

The tests build a temporary git repository from `tests/fixtures/` (an invented fleet) for every
test; nothing outside the temp directory is touched. `tests/fixtures/golden/` pins the snapshot
diff rule and the changelog block format.

```
app/main.py        application factory, request guard (network / cross-site / token), error handlers
app/config.py      settings from the environment, startup checks
app/healthcheck.py python -m app.healthcheck: GET /healthz, exit status for container health checks
app/web.py         templates, auth helpers, cross-site check, safe file responses
app/tunes.py       tuning-session format (validation for the API, read-only listing for the pages)
app/vault.py       fleet.json, notes, YAML, repairs, flights, checklists, photos, docs; surgical edits; git, lock, dirty guard
app/bfparse.py     Betaflight dump parser, diff, lint + switch drift, remap helper
app/index.py       SQLite FTS5 search cache
app/snapshot.py    optional host snapshot tool runner, /dev/ttyACM* presence
app/mcp_server.py  optional MCP server over the JSON API
app/routes/        dashboard, drones, docs, repairs, parts, batteries, flights (+ sites), snapshot, api
app/templates/     Jinja2 + htmx fragments (_*.html)
app/static/        style.css, webserial.js, htmx.min.js (vendored)
examples/vault/    invented example fleet
tests/             pytest; fixtures/ holds the synthetic vault and golden files
scripts/           smoke.py, mcp_smoke.py, make-cert.sh, export-public.sh
deploy/            systemd unit template
```

Vendored htmx: **2.0.4**, `app/static/htmx.min.js`, sha256
`e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447`.

## Credits

Blackbox analysis is [PIDtuna](https://github.com/Manwe-777/pid-tuna) by Manwe-777, a modern port of
PIDtoolbox, which the pages link to at <https://manwe-777.github.io/pid-tuna/>. It is a separate
AGPL-3.0 project and no part of it is included here. Thanks to its author.

## License

MIT, see [LICENSE](LICENSE). Security notes and how to report a problem: [SECURITY.md](SECURITY.md).
