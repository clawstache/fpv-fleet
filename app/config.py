"""Runtime configuration from environment variables (see the README for the full table)."""
from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DB = Path("~/.cache/fleet-app/index.sqlite").expanduser()
TRUE = {"1", "true", "yes", "on"}


class ConfigError(Exception):
    """Bad or missing configuration; shown to the operator as one line, without a traceback."""


def is_loopback(host: str) -> bool:
    """True for localhost names and loopback addresses; anything else is reachable from the network."""
    h = (host or "").strip().strip("[]").lower()
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)   # ::ffff:127.0.0.1 on a dual-stack socket
    return (mapped or ip).is_loopback


@dataclass
class Settings:
    vault: Path | None = None            # FLEET_VAULT, required
    tool: Path | None = None             # FLEET_TOOL: optional host snapshot command
    token: str | None = None
    port: int = 8787
    host: str = "127.0.0.1"
    allow_no_token: bool = False         # FLEET_ALLOW_NO_TOKEN=1: serve the network without a token
    db: Path = DEFAULT_DB
    base_url: str | None = None          # used for QR labels and as an extra allowed Origin
    allowed_hosts: list[str] = field(default_factory=list)   # FLEET_ALLOWED_HOSTS (Host header allow-list)
    snapshot_timeout: int = 90           # seconds before a hung snapshot is killed
    stock_script: Path | None = None     # optional "re-check stock" host script (off by default)
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Settings":
        e = os.environ if env is None else env
        s = cls()

        def number(name: str, default: int) -> int:
            raw = (e.get(name) or "").strip()
            if not raw:
                return default
            try:
                return int(raw)
            except ValueError:
                raise ConfigError(f"{name} must be a whole number, got {raw!r}") from None

        if e.get("FLEET_VAULT"):
            s.vault = Path(e["FLEET_VAULT"]).expanduser()
        if e.get("FLEET_TOOL"):
            s.tool = Path(e["FLEET_TOOL"]).expanduser()
        s.token = e.get("FLEET_TOKEN") or None
        s.port = number("FLEET_PORT", s.port)
        if e.get("FLEET_HOST"):
            s.host = e["FLEET_HOST"].strip()
        s.allow_no_token = (e.get("FLEET_ALLOW_NO_TOKEN") or "").strip().lower() in TRUE
        if e.get("FLEET_DB"):
            s.db = Path(e["FLEET_DB"]).expanduser()
        s.base_url = (e.get("FLEET_BASE_URL") or "").strip() or None
        s.allowed_hosts = [h.strip() for h in (e.get("FLEET_ALLOWED_HOSTS") or "").split(",") if h.strip()]
        s.snapshot_timeout = number("FLEET_SNAPSHOT_TIMEOUT", s.snapshot_timeout)
        if e.get("FLEET_STOCK_SCRIPT"):
            s.stock_script = Path(e["FLEET_STOCK_SCRIPT"]).expanduser()
        return s

    def check_vault(self) -> Path:
        if self.vault is None:
            raise ConfigError("FLEET_VAULT is not set. Point it at your vault directory, for example "
                              "FLEET_VAULT=~/fleet-vault (examples/vault is a starting point; see the README).")
        path = Path(self.vault).expanduser()
        if not path.is_dir():
            raise ConfigError(f"FLEET_VAULT does not exist or is not a directory: {path}")
        return path

    def check_bind(self) -> None:
        """Refuse to listen on the network with no token unless the operator explicitly opted out."""
        if self.token or self.allow_no_token or is_loopback(self.host):
            return
        raise ConfigError(
            f"refusing to listen on {self.host} without a token. Set FLEET_TOKEN to require a login, "
            "or set FLEET_ALLOW_NO_TOKEN=1 to serve a trusted network without one "
            "(anyone who can reach the port can then read and edit the vault). "
            "The default FLEET_HOST=127.0.0.1 needs neither.")
