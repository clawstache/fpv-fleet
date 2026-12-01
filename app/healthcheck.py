"""`python -m app.healthcheck`: exit 0 when the server on this machine answers GET /healthz.

For container health checks (the Dockerfile uses it) and service monitors. Standard library only.
It reads the same environment as the server, so it follows FLEET_PORT, speaks HTTPS when
FLEET_SSL_CERT/FLEET_SSL_KEY are set, and sends a Host header the FLEET_ALLOWED_HOSTS list accepts.
/healthz needs no token and touches nothing in the vault.
"""
from __future__ import annotations

import http.client
import os
import ssl
import sys

WILDCARD_ADDRESSES = {"", "0.0.0.0", "::", "[::]"}


def target(env: dict | None = None) -> tuple[bool, str, int, str | None]:
    """(use TLS, address to connect to, port, Host header or None for the default)."""
    e = os.environ if env is None else env
    tls = bool(e.get("FLEET_SSL_CERT") and e.get("FLEET_SSL_KEY"))
    host = (e.get("FLEET_HOST") or "").strip()
    address = "127.0.0.1" if host in WILDCARD_ADDRESSES else host.strip("[]")   # unset = the default loopback bind
    port = int((e.get("FLEET_PORT") or "8787").strip())
    name = None
    allowed = [h.strip() for h in (e.get("FLEET_ALLOWED_HOSTS") or "").split(",") if h.strip()]
    if allowed and "*" not in allowed:
        first = allowed[0]
        name = "health" + first[1:] if first.startswith("*.") else first
    return tls, address, port, name


def check(env: dict | None = None, timeout: float = 3.0) -> tuple[bool, str]:
    try:
        tls, address, port, name = target(env)
    except ValueError as e:
        return False, f"bad FLEET_PORT: {e}"
    where = f"{'https' if tls else 'http'}://{address}:{port}/healthz"
    try:
        if tls:
            # A liveness probe over loopback: the certificate is issued for the public name, not for this address.
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                address, port, timeout=timeout, context=ssl._create_unverified_context())
        else:
            conn = http.client.HTTPConnection(address, port, timeout=timeout)
        try:
            conn.request("GET", "/healthz", headers={"Host": name} if name else {})
            status = conn.getresponse().status
        finally:
            conn.close()
    except (OSError, http.client.HTTPException) as e:
        return False, f"{where}: {e}"
    return status == 200, f"{where}: HTTP {status}"


def main() -> int:
    ok, detail = check()
    if not ok:
        print(f"fleet-app healthcheck failed: {detail}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
