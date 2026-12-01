"""`python -m app.healthcheck` (the container health check) and the static shape of the Docker files."""
from __future__ import annotations

import fnmatch
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from app import healthcheck
from tests.conftest import ROOT
from tests.test_security import free_port, raw, start_live, stop_live


def test_target_follows_the_server_configuration():
    assert healthcheck.target({}) == (False, "127.0.0.1", 8787, None)
    assert healthcheck.target({"FLEET_HOST": "0.0.0.0", "FLEET_PORT": "9000"}) == (False, "127.0.0.1", 9000, None)
    assert healthcheck.target({"FLEET_HOST": "::"})[1] == "127.0.0.1"
    assert healthcheck.target({"FLEET_HOST": "192.0.2.10"})[1] == "192.0.2.10"       # a specific bind address
    assert healthcheck.target({"FLEET_HOST": "[::1]"})[1] == "::1"
    assert healthcheck.target({"FLEET_SSL_CERT": "c.pem", "FLEET_SSL_KEY": "k.pem"})[0] is True
    assert healthcheck.target({"FLEET_SSL_CERT": "c.pem"})[0] is False                # same rule as `python -m app`
    assert healthcheck.target({"FLEET_ALLOWED_HOSTS": " fleet.lan , 192.0.2.10"})[3] == "fleet.lan"
    assert healthcheck.target({"FLEET_ALLOWED_HOSTS": "*.example.net"})[3] == "health.example.net"
    assert healthcheck.target({"FLEET_ALLOWED_HOSTS": "fleet.lan,*"})[3] is None
    ok, detail = healthcheck.check({"FLEET_PORT": "http"})
    assert not ok and "FLEET_PORT" in detail


def run_check(**env) -> subprocess.CompletedProcess:
    base = {k: v for k, v in os.environ.items() if not k.startswith("FLEET_")}
    return subprocess.run([sys.executable, "-m", "app.healthcheck"], cwd=ROOT, env={**base, **env},
                          capture_output=True, text=True, timeout=30)


def test_healthcheck_against_running_servers(vault_dir, tmp_path):
    # Nothing listening: unhealthy, with one line on stderr and no traceback.
    dead = str(free_port())
    r = run_check(FLEET_PORT=dead)
    assert r.returncode == 1 and r.stderr.startswith("fleet-app healthcheck failed: http://127.0.0.1:" + dead)
    assert len(r.stderr.strip().splitlines()) == 1 and "Traceback" not in r.stderr

    # A token is set (as in a container): /healthz needs none. The check is told the server listens on
    # 0.0.0.0, as the image's environment says, and so probes loopback.
    srv = start_live(vault_dir, tmp_path, FLEET_TOKEN="health-token")
    try:
        assert raw(srv.port, "GET", "/api/fleet")[0] == 401
        r = run_check(FLEET_PORT=str(srv.port), FLEET_HOST="0.0.0.0", FLEET_TOKEN="health-token")
        assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    finally:
        stop_live(srv)

    # A Host allow-list: a request for "127.0.0.1" is refused, the check still passes.
    port = free_port()
    env = {"FLEET_VAULT": str(vault_dir), "FLEET_DB": str(tmp_path / "hosts.sqlite"), "FLEET_PORT": str(port),
           "FLEET_ALLOWED_HOSTS": "fleet.test"}
    base = {k: v for k, v in os.environ.items() if not k.startswith("FLEET_")}
    proc = subprocess.Popen([sys.executable, "-m", "app"], cwd=ROOT, env={**base, **env},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 15
        while not healthcheck.check(env)[0] and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.1)
        assert healthcheck.check(env) == (True, f"http://127.0.0.1:{port}/healthz: HTTP 200")
        assert raw(port, "GET", "/healthz")[0] == 400
        ok, detail = healthcheck.check({"FLEET_PORT": str(port)})
        assert not ok and detail.endswith("HTTP 400")
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _ignored(path: str, patterns: list[str]) -> bool:
    parts = Path(path).parts
    return any(fnmatch.fnmatch(parts[0], p.strip("/")) or fnmatch.fnmatch(path, p.strip("/")) for p in patterns)


def test_docker_files_are_consistent_with_the_repository():
    """No Docker daemon is needed: the image must be buildable from tracked files that .dockerignore keeps,
    run the app the documented way and declare its health check."""
    docker = (ROOT / "Dockerfile").read_text()
    lines = [l for l in docker.splitlines() if l.strip() and not l.lstrip().startswith("#")]
    patterns = [l.strip() for l in (ROOT / ".dockerignore").read_text().splitlines() if l.strip() and not l.startswith("#")]
    assert not any(p.startswith("!") for p in patterns)                    # the simple matcher above has no negation
    sources = [s for l in lines if l.startswith("COPY ") for s in l.split()[1:-1]]
    assert sources == ["pyproject.toml", "README.md", "LICENSE", "app"]
    for s in sources:
        assert (ROOT / s).exists() and not _ignored(s, patterns), s
    assert not _ignored("app/healthcheck.py", patterns) and not _ignored("uv.lock", patterns)
    readme = re.search(r'^readme = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M).group(1)
    assert readme in sources                                                 # pip needs it to build the package

    assert lines[-1] == 'CMD ["python", "-m", "app"]'
    env = next(l for l in lines if l.startswith("ENV "))
    assert "FLEET_HOST=0.0.0.0" in env and "FLEET_VAULT=/vault" in env and "FLEET_PORT=8787" in env
    assert "FLEET_TOKEN" not in env and "FLEET_ALLOW_NO_TOKEN" not in env   # never baked in: the operator chooses
    health = next(l for l in lines if l.startswith("HEALTHCHECK "))
    assert health.endswith('CMD ["python", "-m", "app.healthcheck"]')
    assert "curl" not in "\n".join(lines) and "wget" not in "\n".join(lines)
    # Unprivileged, and the vault mount point belongs to that user before the volume is declared.
    order = [next(i for i, l in enumerate(lines) if needle in l) for needle in
             ("useradd --create-home --uid 1000 fleet", "install -d -o fleet -g fleet /vault", "USER fleet", "VOLUME /vault")]
    assert order == sorted(order)
    assert "safe.directory" not in docker
    assert "FLEET_TOKEN" in docker and "FLEET_ALLOW_NO_TOKEN=1" in docker   # the choice is explained in the file

    compose = (ROOT / "compose.yaml").read_text()
    for needle in ('FLEET_TOKEN: "${FLEET_TOKEN:-}"', 'FLEET_ALLOW_NO_TOKEN: "${FLEET_ALLOW_NO_TOKEN:-}"',
                   'user: "${FLEET_UID:-1000}:${FLEET_GID:-1000}"', ":/vault", '"127.0.0.1:8787:8787"'):
        assert needle in compose, needle
