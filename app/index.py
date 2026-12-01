"""SQLite FTS5 search index — a rebuildable cache only.

Rebuilt from the vault on start, whenever the indexed files' signature (count + max mtime)
changes, and whenever the database file disappears.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from . import vault as V


class Index:
    def __init__(self, vault: V.Vault, db_path: Path):
        self.vault = vault
        self.db_path = Path(db_path).expanduser()
        self._sig: tuple[int, int] | None = None
        self._lock = threading.Lock()
        self.fts = True

    # ---- lifecycle --------------------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db_path, check_same_thread=False)
        con.row_factory = sqlite3.Row
        return con

    def ensure(self) -> bool:
        """Rebuild if missing or stale. Returns True when a rebuild happened."""
        with self._lock:
            sig = self.vault.signature()
            if self.db_path.exists() and self._sig == sig:
                try:
                    con = self._connect()
                    con.execute("select count(*) from docs").fetchone()
                    con.close()
                    return False
                except sqlite3.Error:
                    pass
            self._rebuild(sig)
            return True

    def _rebuild(self, sig: tuple[int, int]) -> None:
        if self.db_path.exists():
            self.db_path.unlink()
        for suffix in ("-journal", "-wal", "-shm"):
            p = Path(str(self.db_path) + suffix)
            if p.exists():
                p.unlink()
        con = self._connect()
        try:
            try:
                con.execute("create virtual table docs using fts5(kind, ref, title, body, url, tokenize='unicode61')")
                self.fts = True
            except sqlite3.OperationalError:
                con.execute("create table docs(kind, ref, title, body, url)")
                self.fts = False
            con.executemany("insert into docs(kind, ref, title, body, url) values (?,?,?,?,?)", list(self._documents()))
            con.commit()
        finally:
            con.close()
        self._sig = sig

    # ---- documents --------------------------------------------------------------------------
    def _documents(self):
        v = self.vault
        drone_by_note = {d.note: d for d in v.drones()}
        for p in v.notes():
            text = p.read_text()
            d = drone_by_note.get(p.name)
            url = f"/drone/{d.key}" if d else f"/note/{p.stem}"
            title = d.name if d else p.stem
            for s in V.parse_sections(text):
                if s.title.lower() in ("changelog", "open issues") and d:
                    continue
                yield ("note", p.stem, f"{title} › {s.title}", s.body, url)
            if d:
                for e in v.changelog(d.key):
                    yield ("changelog", d.key, f"{d.name} changelog {e.date}", e.text + "\n" + "\n".join(e.sub), f"/drone/{d.key}?tab=changelog")
                for i in v.issues(d.key):
                    yield ("issue", d.key, f"{d.name} issue" + (" (done)" if i.done else ""), i.text, f"/drone/{d.key}?tab=issues")
        for r in v.repairs():
            yield ("repair", r.id, f"{r.id} {r.title} [{r.status}]", (r.drone or "") + "\n" + r.body, f"/repairs/{r.id}")
        for p in v.parts():
            body = " ".join(str(p.get(k, "")) for k in ("id", "name", "category", "status", "vendor", "notes", "drone", "for_drone", "repair"))
            if p.get("components"):
                body += " " + " ".join(f"{k} {x}" for k, x in p["components"].items())
            yield ("part", p["id"], f"{p['name']} [{p['status']}]", body, f"/parts/{p['id']}")
        for b in v.batteries():
            yield ("battery", str(b["id"]), f"{b['id']} {b.get('cells', '?')}S {b.get('capacity_mah', '?')} mAh [{b['status']}]",
                   " ".join(str(b.get(k, "")) for k in ("brand", "chemistry", "notes")) + " " + " ".join(b.get("drones") or []), f"/batteries/{b['id']}")
        for s in v.sites():
            yield ("site", str(s.get("id")), str(s.get("name")), " ".join(str(s.get(k, "")) for k in ("rules", "permit", "notes")), "/sites")
        for f in v.flights():
            yield ("flight", f["rel"], f"flight {f['drone']} {f.get('date', '')} {f.get('outcome', '')}",
                   " ".join(str(f.get(k, "")) for k in ("site", "battery", "notes")), f"/flights/{f['drone']}/{f['dir']}")

    # ---- query ------------------------------------------------------------------------------
    def search(self, q: str, limit: int = 50) -> list[dict]:
        q = q.strip()
        if not q:
            return []
        self.ensure()
        con = self._connect()
        try:
            if self.fts:
                terms = " ".join(f'"{t}"' for t in q.replace('"', " ").split())
                rows = con.execute(
                    "select kind, ref, title, url, snippet(docs, 3, '[', ']', '…', 18) as snip from docs where docs match ? order by rank limit ?",
                    (terms, limit)).fetchall()
            else:
                like = f"%{q}%"
                rows = con.execute("select kind, ref, title, url, substr(body, 1, 160) as snip from docs where title like ? or body like ? limit ?",
                                   (like, like, limit)).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.OperationalError:
            return []
        finally:
            con.close()

    def count(self) -> int:
        self.ensure()
        con = self._connect()
        try:
            return con.execute("select count(*) from docs").fetchone()[0]
        finally:
            con.close()
