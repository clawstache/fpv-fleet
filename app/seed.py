"""First-run seed files: empty YAML registries with a header comment.

Used by the one-click Setup page. Nothing is invented: batteries.yaml and sites.yaml start as empty
lists, and parts.yaml, notes and repair tickets are never generated.
"""
from __future__ import annotations

from .vault import Vault

BATTERIES_EMPTY = Vault.BATTERIES_HEADER + "[]\n"
SITES_EMPTY = Vault.SITES_HEADER + "[]\n"

SEEDS = {
    "batteries.yaml": BATTERIES_EMPTY,
    "sites.yaml": SITES_EMPTY,
}


def missing(vault: Vault) -> list[str]:
    return [rel for rel in SEEDS if not (vault.path / rel).exists()]


def apply(vault: Vault, only: list[str] | None = None) -> list[str]:
    with vault.lock:
        todo = [rel for rel in missing(vault) if only is None or rel in only]
        if todo:
            vault.write_files({rel: SEEDS[rel] for rel in todo}, "fleet-app: seed " + ", ".join(todo))
        return todo
