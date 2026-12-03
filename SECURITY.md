# Security

## What this app is for

FPV Fleet Manager is a personal tool meant to run on your own computer or home network. It edits
files in a directory you give it (the vault) and commits them to git. It is **not** designed to be
exposed to the internet, and it has a single shared secret rather than user accounts.

## Trust model

**Whoever can use the app can read and change everything in the vault.** There are no roles.
Concretely, a person (or program) with access can:

- read every note, part, repair, flight and uploaded file in the vault, and the vault's path;
- edit those files and create git commits in the vault;
- upload images, PDFs and log files into the vault (25 MB each);
- start the host snapshot tool, if you configured one (`FLEET_TOOL`), and the stock script
  (`FLEET_STOCK_SCRIPT`), with no arguments they control beyond a note and a USB serial port name.

They cannot, through the app, read files outside the vault (other than paths you list yourself under
`files` in `fleet.json`), run arbitrary commands, or write to a flight controller.

Who has access depends on how you start it:

| Mode | Who can use it |
|---|---|
| Default (`FLEET_HOST` unset → `127.0.0.1`) | Programs on the same computer. |
| `FLEET_HOST=<network address>` + `FLEET_TOKEN` | Anyone on that network who knows the token. |
| `FLEET_HOST=<network address>` + `FLEET_ALLOW_NO_TOKEN=1` | **Anyone who can reach the port.** Only for a network where you trust every device and every person. |

The app refuses to start on a network address without one of the last two, and refuses requests
that arrive on a network address in the same situation if it is started through another ASGI server.

### Things the vault owner is trusted with

The vault's own content is treated as yours: `fleet.json` may list files anywhere on disk to show
on a drone's Files tab, and notes are rendered as Markdown (raw HTML in notes is not rendered).
Do not point the app at a vault written by someone you do not trust.

## Protections that do not depend on the token

- **Cross-site requests.** Any `POST`/`PUT`/`PATCH`/`DELETE` whose `Origin` header is not the app's
  own address (or `FLEET_BASE_URL`), or that a browser marks `Sec-Fetch-Site: cross-site`, is
  refused with 403. A web page you happen to have open therefore cannot make your browser edit the
  vault, with or without a token. Clients that send neither header (curl, scripts, the MCP server)
  are not browsers and are let through to the token check.
- **Framing.** Responses carry `X-Frame-Options: SAMEORIGIN`, so other sites cannot embed the app
  to trick you into clicking.
- **Uploads and downloads.** Only images (jpg, png, gif, webp, avif), PDFs, text and flight logs
  (`.bbl`, `.bfl`, `.txt`, `.csv`) are accepted; never HTML or SVG. Files are served with a fixed
  content type, `X-Content-Type-Options: nosniff` and a sandboxing Content-Security-Policy, and
  anything that is not an image or PDF is sent as a download. Request bodies are capped while they
  are being received.
- **Paths.** Every route that serves or writes a file checks the drone, part or ticket first and
  then that the resolved path is inside the directory it belongs to. Reference docs are looked up
  through their owner's `docs.yaml`, so only files that were uploaded as docs can be fetched.
- **One link that leaves the app.** "Blackbox analysis" opens the hosted PIDtuna
  (`manwe-777.github.io/pid-tuna`) in a new tab with `rel="noopener"`. The app loads nothing from
  that site, sends it nothing from the vault, and `Referrer-Policy: same-origin` keeps the address
  of the page you came from out of the request. What you do on that site is between you and it.

## Recommendations

- Prefer a token over `FLEET_ALLOW_NO_TOKEN=1`. Generate one with `openssl rand -hex 24`, and keep
  it out of files that are world-readable or committed anywhere.
- Without a token, set `FLEET_ALLOWED_HOSTS` to the names and addresses you actually use for the
  app. This closes DNS rebinding, where a hostile website points its own domain name at your
  server's address so that its requests look same-origin. Serving HTTPS also prevents it.
- Use HTTPS (`FLEET_SSL_CERT` / `FLEET_SSL_KEY`) when a token travels over a network you share.
  The login cookie is marked `Secure` when the app is served over HTTPS. It holds a value derived
  from the token, not the token.
- Wrong tokens are rate limited per client address (10 per minute). This slows guessing; it is not
  a substitute for a long random token.
- Keep the vault in git and push it somewhere you control. Every app change is one commit, so
  anything unwanted can be reverted.
- For the MCP server, leave `FLEET_MCP_UPLOAD_DIR` unset unless you need local file uploads, and
  then point it at a dedicated directory. An assistant that reads untrusted text can be talked into
  misusing its tools; this limits what it can reach to the fleet API and that one directory.
- Do not expose the app directly to the internet. Put it behind a VPN instead.

## Known limitations

- One shared token; no per-user accounts, no audit trail beyond the git history.
- The rate limiter keys on the client address, so clients behind one proxy or NAT share a limit.
- If a commit fails after files were written (for example another git process holds the lock), the
  files stay changed and the app reports them as uncommitted until you commit or adopt them.
- Writes are done one at a time (one lock per vault) on worker threads. A slow git commit delays the
  writes queued behind it, not reads or the server itself; git is run without a timeout, so a git
  that hangs (for example a commit hook waiting for input) holds up later writes until it exits.
- Dependencies are declared with minimum versions. `uv.lock` pins the versions the tests ran with for
  `uv sync`; `pip install` and the Docker image take the newest allowed releases instead.

## Reporting a vulnerability

Please report security problems privately through the repository's security advisory form
("Report a vulnerability" on the Security tab) rather than in a public issue. Include the version
or commit, how you started the app, and the request that shows the problem.
