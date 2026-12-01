"""Test fixtures: every test runs on a temp git repo built from the synthetic tests/fixtures/vault."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIXTURES = ROOT / "tests" / "fixtures"
FIXTURE = FIXTURES / "vault"      # invented drones, parts and Betaflight dumps; no real data
SEED_DIR = FIXTURES / "seed"      # a repair ticket, packs and a site layered on top for most tests
GOLDEN = FIXTURES / "golden"
STUBS = ROOT / "tests" / "stubs"

# Hermetic git: the developer's global/system config (signing, hooks, identity) must not leak in.
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
for _k in [k for k in os.environ if k.startswith("FLEET_")]:
    os.environ.pop(_k)

from app import seed as seedmod  # noqa: E402
from app.config import Settings  # noqa: E402
from app.vault import Vault  # noqa: E402


def git(path: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(path), "-c", "user.name=test", "-c", "user.email=test@localhost", *args],
                          capture_output=True, text=True, check=False)


def make_vault(tmp: Path, seed: bool = True) -> Path:
    """Copy the fixture vault, turn it into a git repo with a clean baseline, overlay seed files (committed)."""
    dst = tmp / "vault"
    shutil.copytree(FIXTURE, dst)
    assert git(dst, "init", "-q", "-b", "main").returncode == 0
    git(dst, "add", "-A")
    assert git(dst, "commit", "-q", "-m", "test baseline (fixture copy)").returncode == 0
    if seed:
        seedmod.apply(Vault(dst))
        shutil.copytree(SEED_DIR, dst, dirs_exist_ok=True)   # R-0001, two example packs, one site
        git(dst, "add", "-A")
        git(dst, "commit", "-q", "-m", "test seed")
    assert not git(dst, "status", "--porcelain").stdout.strip()
    return dst


@pytest.fixture
def vault_dir(tmp_path: Path) -> Path:
    return make_vault(tmp_path)


@pytest.fixture
def vault(vault_dir: Path) -> Vault:
    return Vault(vault_dir)


def make_settings(vault_dir: Path, tmp: Path, **kw) -> Settings:
    kw.setdefault("tool", STUBS / "fleet_ok.sh")
    return Settings(vault=vault_dir, db=tmp / "cache" / "index.sqlite", **kw)


@pytest.fixture
def settings(vault_dir: Path, tmp_path: Path) -> Settings:
    return make_settings(vault_dir, tmp_path)


@pytest.fixture
def client(settings: Settings):
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app(settings)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def token_client(vault_dir: Path, tmp_path: Path):
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app(make_settings(vault_dir, tmp_path, token="s3cret"))
    with TestClient(app, follow_redirects=False) as c:
        yield c
