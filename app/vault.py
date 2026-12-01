"""Vault access: fleet.json, drone notes, YAML files, repairs, flights; surgical markdown edits;
git commit helper and dirty-file guard.

Every write goes through `Vault.write_files()`: guard each touched file (409 if it has
uncommitted changes), write atomically, then `git add -- <files>` + one commit.  We never
`git add -A`, so edits made elsewhere (an editor, Obsidian) to other files are left alone.
Read-modify-write methods hold the vault lock, so concurrent requests cannot lose updates.
"""
from __future__ import annotations

import datetime as dt
import functools
import io
import json
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from . import bfparse

# --- errors ------------------------------------------------------------------------------------


class VaultError(Exception):
    status = 500


class NotFound(VaultError):
    status = 404


class DirtyFile(VaultError):
    """The file has uncommitted changes in the vault (Obsidian edit in progress?)."""
    status = 409

    def __init__(self, rel: str, status_line: str = ""):
        super().__init__(f"{rel} has uncommitted changes in the vault ({status_line.strip() or 'dirty'}); "
                         f"commit them in git (or use Adopt) before the app writes to it.")
        self.rel = rel


class BadInput(VaultError):
    status = 400


class TooLarge(VaultError):
    status = 413


# --- constants ---------------------------------------------------------------------------------

PART_STATUSES = ["wishlist", "ordered", "in_stock", "installed", "damaged", "used", "returned"]
PART_CATEGORIES = ["fc", "esc", "motor", "prop", "frame", "vtx", "camera", "antenna", "rx", "gps", "pdb", "cap",
                   "wire", "chip", "battery", "radio", "charger", "tool", "other"]
REPAIR_STATUSES = ["open", "diagnosing", "waiting_parts", "repairing", "testing", "closed", "wontfix"]
REPAIR_OPEN = [s for s in REPAIR_STATUSES if s not in ("closed", "wontfix")]
BATTERY_STATUSES = ["active", "storage", "retired", "damaged"]
BATTERY_CHEMISTRIES = ["lipo", "lihv", "liion"]
FLIGHT_OUTCOMES = ["ok", "crash", "drop", "failsafe"]
BATTERY_EVENTS = ["charged", "storage", "flown", "discharged"]
DOC_TYPES = ["pinout", "wiring", "schematic", "manual", "datasheet", "photo", "other"]
DOC_KINDS = {"parts": "part", "drones": "drone"}
DOC_MAX_BYTES = 25 * 1024 * 1024
UPLOAD_MAX_BYTES = 25 * 1024 * 1024     # photos and flight attachments
SNAPSHOT_MAX_CHARS = 2 * 1024 * 1024    # a `diff all` dump is a few kB
# Uploads are served back from the app origin, so only these extensions are ever stored.
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif"}
FLIGHT_ATTACH_EXT = {"blackbox": {".bbl", ".bfl", ".txt"}, "edgetx_log": {".csv"}}
FLIGHT_EXT = {e for exts in FLIGHT_ATTACH_EXT.values() for e in exts}
# Drone keys become directory names (configs/<key>/, photos/<key>/ …).
KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# What POST /parts/{id} may set. Computed/read-only keys are ignored; anything else is refused.
PART_FIELDS = ("name", "category", "qty", "status", "drone", "for_drone", "repair", "vendor", "url", "price",
               "ordered", "eta", "received", "bought", "tracking", "order", "notes", "components")
PART_READONLY = ("id", "_index", "any_drone", "total", "tracking_url", "history")
# extension -> (media type, magic check). No SVG/HTML: these files are served back from the app origin.
DOC_MEDIA = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".avif": "image/avif", ".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
}

COMMISSIONING_ITEMS = [
    "Board orientation / gyro arrows correct in Setup tab",
    "Motor order verified (props off)",
    "Motor direction verified (props off)",
    "Props-off arm test (ARM switch, prearm)",
    "Failsafe test (radio off → expected procedure)",
    "First hover (low, open area)",
    "GPS Rescue test (radio off while hovering 20–30 m out)",
]
PREFLIGHT_ITEMS = [
    "Props tight, correct direction",
    "Antennas on (VTX never powered without both)",
    "Battery strap + lead inspected",
    "Radio model matches quad, switches all up",
    "GPS sats ≥ 8 / home set",
    "Arm check: props spin, no vibration",
]

DATE_RE = r"(\d{4}-\d\d-\d\d)"
CHANGELOG_RE = re.compile(r"^- \*\*" + DATE_RE + r"\*\* ?(.*)$")
ISSUE_RE = re.compile(r"^- \[([ xX])\] (.*)$")
HEADING_RE = re.compile(r"^(#{1,6}) (.+?)\s*$")
WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")
SNAP_TS_RE = re.compile(r"^(\d{4}-\d\d-\d\d)_(\d\d)(\d\d)(\d\d)")


def yaml_rt() -> YAML:
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=2, offset=0)
    y.default_flow_style = None
    return y


def yaml_dumps(data: Any) -> str:
    buf = io.StringIO()
    yaml_rt().dump(data, buf)
    return buf.getvalue()


def yaml_loads(text: str) -> Any:
    return yaml_rt().load(text)


def today() -> dt.date:
    return dt.date.today()


def now_stamp() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")


def slugify(s: str, maxlen: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()
    return s[:maxlen].strip("-") or "x"


def plain(obj: Any) -> Any:
    """Convert ruamel containers into plain python (for templates / JSON)."""
    if isinstance(obj, dict):
        return {str(k): plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [plain(v) for v in obj]
    if isinstance(obj, (dt.date, dt.datetime)):
        return obj.isoformat()
    return obj


# --- data classes ----------------------------------------------------------------------------


@dataclass
class Drone:
    key: str
    name: str
    board_name: str = ""
    craft_name: str | None = None
    note: str = ""
    files: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    @property
    def note_stem(self) -> str:
        return self.note[:-3] if self.note.endswith(".md") else self.note


@dataclass
class Section:
    level: int
    title: str
    start: int   # heading line index
    end: int     # exclusive end line index
    lines: list[str]

    @property
    def body(self) -> str:
        return "\n".join(self.lines[1:])


@dataclass
class Issue:
    index: int
    done: bool
    text: str
    line_no: int


@dataclass
class ChangelogEntry:
    date: str
    text: str
    sub: list[str] = field(default_factory=list)
    line_no: int = 0


@dataclass
class Repair:
    id: str
    path: Path
    meta: dict
    body: str

    @property
    def status(self) -> str:
        return str(self.meta.get("status", "open"))

    @property
    def is_open(self) -> bool:
        return self.status in REPAIR_OPEN

    @property
    def drone(self) -> str | None:
        return self.meta.get("drone")

    @property
    def title(self) -> str:
        return str(self.meta.get("title", self.id))

    @property
    def parts(self) -> list[str]:
        return [str(p) for p in (self.meta.get("parts") or [])]

    def log_entries(self) -> list[ChangelogEntry]:
        return parse_changelog(self.body, "Log")

    def sections(self) -> list[Section]:
        return parse_sections(self.body)


# --- markdown helpers (pure) ------------------------------------------------------------------


def parse_sections(text: str) -> list[Section]:
    lines = text.split("\n")
    heads = [(i, len(m.group(1)), m.group(2)) for i, l in enumerate(lines) if (m := HEADING_RE.match(l))]
    out = []
    for n, (i, level, title) in enumerate(heads):
        end = len(lines)
        for j, lvl, _ in heads[n + 1:]:
            if lvl <= level:
                end = j
                break
        out.append(Section(level, title, i, end, lines[i:end]))
    return out


def find_section(text: str, title: str, level: int | None = 2) -> Section | None:
    want = title.strip().lower()
    for s in parse_sections(text):
        if s.title.strip().lower() == want and (level is None or s.level == level):
            return s
    for s in parse_sections(text):   # tolerate "## Hardware (planned / donors)"
        if s.title.strip().lower().startswith(want) and (level is None or s.level == level):
            return s
    return None


def parse_issues(text: str) -> list[Issue]:
    sec = find_section(text, "Open issues")
    if not sec:
        return []
    out = []
    for off, line in enumerate(sec.lines):
        m = ISSUE_RE.match(line)
        if m:
            out.append(Issue(len(out), m.group(1).lower() == "x", m.group(2), sec.start + off))
    return out


def parse_changelog(text: str, title: str = "Changelog") -> list[ChangelogEntry]:
    sec = find_section(text, title)
    if not sec:
        return []
    out: list[ChangelogEntry] = []
    for off, line in enumerate(sec.lines[1:], start=1):
        m = CHANGELOG_RE.match(line)
        if m:
            out.append(ChangelogEntry(m.group(1), m.group(2), line_no=sec.start + off))
        elif out and line.startswith((" ", "\t")) and line.strip().startswith("- "):
            out[-1].sub.append(line.strip()[2:])
    return out


def parse_ports_section(text: str) -> dict[str, str]:
    sec = find_section(text, "Ports")
    out: dict[str, str] = {}
    if not sec:
        return out
    for line in sec.lines[1:]:
        m = re.match(r"^\s*[-*]\s*\**((?:UART|SoftSerial|USB|VCP)\s*\d*)\**\s*[:—–-]\s*(.*)$", line, re.I)
        if m:
            out[m.group(1).replace(" ", "").upper()] = m.group(2).strip()
    return out


def toggle_issue_text(text: str, index: int) -> tuple[str, Issue]:
    issues = parse_issues(text)
    if index < 0 or index >= len(issues):
        raise NotFound(f"issue #{index} not found")
    it = issues[index]
    lines = text.split("\n")
    mark = "[ ]" if it.done else "[x]"
    lines[it.line_no] = re.sub(r"^- \[[ xX]\]", "- " + mark, lines[it.line_no], count=1)
    return "\n".join(lines), Issue(index, not it.done, it.text, it.line_no)


def add_issue_text(text: str, issue: str) -> str:
    issue = issue.strip().replace("\n", " ")
    if not issue:
        raise BadInput("empty issue")
    new_line = f"- [ ] {issue}"
    sec = find_section(text, "Open issues")
    if not sec:
        sep = "" if text.endswith("\n") else "\n"
        return text + sep + "\n## Open issues\n" + new_line + "\n"
    lines = text.split("\n")
    # insert after the last checkbox line in the section, else right after the heading
    last = sec.start
    for off, line in enumerate(sec.lines):
        if ISSUE_RE.match(line):
            last = sec.start + off
    lines.insert(last + 1, new_line)
    return "\n".join(lines)


def add_changelog_text(text: str, line: str) -> str:
    """The line goes right after `## Changelog\\n` (newest first); the section is added if missing."""
    marker = "## Changelog\n"
    if marker not in text:
        text += "\n" + marker
    head, tail = text.split(marker, 1)
    return head + marker + line.rstrip() + "\n" + tail


def changelog_line(text: str, date: dt.date | None = None) -> str:
    return f"- **{date or today()}** {text.strip()}\n"


def append_log_text(body: str, line: str, title: str = "Log") -> str:
    """Repair ticket log: dated bullet inserted right after the `## Log` heading (newest first)."""
    sec = find_section(body, title)
    if not sec:
        sep = "" if body.endswith("\n") or not body else "\n"
        return body + sep + f"\n## {title}\n" + line.rstrip() + "\n"
    lines = body.split("\n")
    lines.insert(sec.start + 1, line.rstrip())
    return "\n".join(lines)


def split_front_matter(text: str) -> tuple[str, str]:
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            return text[4:end + 1], text[end + 5:]
        if text.endswith("\n---"):
            return text[4:-3], ""
    return "", text


def join_front_matter(fm_text: str, body: str) -> str:
    return "---\n" + fm_text.rstrip("\n") + "\n---\n" + body


# --- the vault -------------------------------------------------------------------------------

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _vault_lock(path: Path) -> threading.RLock:
    """One re-entrant lock per vault directory for the whole process, shared by every Vault object."""
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(path), threading.RLock())


def locked(fn):
    """Run a Vault method under the vault lock: its read-modify-write-commit is one critical section."""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self.lock:
            return fn(self, *args, **kwargs)
    return wrapper


def _atomic_write(p: Path, data: bytes) -> None:
    """Write via a temp file in the same directory + os.replace, so readers never see a torn file."""
    target = p.resolve() if p.is_symlink() else p
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.fleet-tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if target.exists():
            shutil.copymode(target, tmp)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()


class Vault:
    def __init__(self, path: Path | str):
        self.path = Path(path).expanduser().resolve()
        if not self.path.is_dir():
            raise VaultError(f"vault not found: {self.path}")
        self._git_identity: list[str] | None = None
        self.lock = _vault_lock(self.path)

    # ---- fleet.json / drones ----------------------------------------------------------------
    @property
    def has_fleet(self) -> bool:
        return (self.path / "fleet.json").is_file()

    @property
    def fleet(self) -> dict:
        """fleet.json as {drone-key: {...}}. A missing file is an empty fleet; a broken one is a clear error."""
        p = self.path / "fleet.json"
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text())
        except (ValueError, OSError) as e:
            raise VaultError(f"fleet.json cannot be read as JSON ({e}); fix it in the vault") from None
        if not isinstance(data, dict):
            raise VaultError('fleet.json must be a JSON object: {"drone-key": {"name": ...}, ...}')
        for key, d in data.items():
            if not KEY_RE.fullmatch(key) or ".." in key:
                raise VaultError(f"fleet.json: drone key {key!r} may only use letters, digits, '.', '_' and '-'")
            if not isinstance(d, dict):
                raise VaultError(f"fleet.json: the entry for {key!r} must be an object")
            note = d.get("note", "")
            if not isinstance(note, str) or Path(note).is_absolute() or ".." in Path(note).parts:
                raise VaultError(f"fleet.json: note for {key!r} must be a file name inside the vault")
        return data

    def drones(self) -> list[Drone]:
        out = []
        for key, d in self.fleet.items():
            known = {"name", "board_name", "craft_name", "note", "files"}
            out.append(Drone(key, str(d.get("name") or key), str(d.get("board_name") or ""), d.get("craft_name"),
                             d.get("note") or f"{key}.md", d.get("files") or [], {k: v for k, v in d.items() if k not in known}))
        return out

    def _drone_dir(self, top: str, key: str) -> Path:
        """<vault>/<top>/<key> for a known drone; the key is checked first, then the resolved path
        must still be inside <vault>/<top>."""
        self.drone(key)
        base = (self.path / top).resolve()
        d = (base / key).resolve()
        if d == base or not d.is_relative_to(base):
            raise NotFound(f"unknown drone {key!r}")
        return d

    @staticmethod
    def _plain_name(name: str) -> bool:
        """A single path component that is not hidden: safe to join onto a directory."""
        return bool(name) and name == Path(name).name and not name.startswith(".") and "\\" not in name and "\0" not in name

    def drone(self, key: str) -> Drone:
        for d in self.drones():
            if d.key == key:
                return d
        raise NotFound(f"unknown drone {key!r}")

    def drone_keys(self) -> list[str]:
        return list(self.fleet.keys())

    def note_path(self, key: str) -> Path:
        return self.path / self.drone(key).note

    def note_text(self, key: str) -> str:
        p = self.note_path(key)
        return p.read_text() if p.is_file() else ""

    def notes(self) -> list[Path]:
        return sorted(p for p in self.path.glob("*.md"))

    def radio_note(self) -> Path | None:
        for p in self.notes():
            if "radio" in p.stem.lower() or "tx16s" in p.stem.lower():
                return p
        return None

    def note_by_stem(self, stem: str) -> Path | None:
        if not self._plain_name(stem):
            return None
        p = self.path / f"{stem}.md"
        if p.is_file():
            return p
        low = stem.lower()
        for q in self.notes():
            if q.stem.lower() == low:
                return q
        return None

    def wikilink_targets(self) -> dict[str, str]:
        """note stem (lowercase) -> app URL."""
        m = {}
        for d in self.drones():
            m[d.note_stem.lower()] = f"/drone/{d.key}"
        for p in self.notes():
            m.setdefault(p.stem.lower(), f"/note/{p.stem}")
        return m

    def drone_files(self, key: str) -> list[dict]:
        d = self.drone(key)
        out = []
        items = d.files
        if isinstance(items, dict):
            items = [{"label": k, "path": v} for k, v in items.items()]
        for it in items:
            if isinstance(it, str):
                it = {"label": Path(it).name, "path": it}
            p = Path(str(it.get("path", ""))).expanduser()
            if not p.is_absolute():
                p = self.path / p
            out.append({"label": it.get("label") or p.name, "path": str(p), "exists": p.exists(), "is_dir": p.is_dir(),
                        "entries": sorted(x.name for x in p.iterdir())[:200] if p.is_dir() else []})
        return out

    # ---- snapshots -------------------------------------------------------------------------
    def snapshots(self, key: str) -> list[Path]:
        d = self._drone_dir("configs", key)
        return sorted(p for p in d.glob("*.txt") if p.is_file() and not p.is_symlink()) if d.is_dir() else []

    def snapshot_path(self, key: str, name: str) -> Path:
        if not self._plain_name(name) or not name.endswith(".txt"):
            raise NotFound("bad snapshot name")
        base = self._drone_dir("configs", key)
        p = base / name
        if p.is_symlink() or not p.is_file() or p.resolve().parent != base:
            raise NotFound(f"snapshot {name} not found")
        return p

    @staticmethod
    def snapshot_time(p: Path) -> dt.datetime | None:
        m = SNAP_TS_RE.match(p.name)
        if not m:
            return None
        try:
            return dt.datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}:{m.group(3)}:{m.group(4)}")
        except ValueError:   # e.g. a hand-named 2026-13-45_999999.txt
            return None

    def latest_dump(self, key: str) -> bfparse.Dump | None:
        s = self.snapshots(key)
        return bfparse.parse_dump(s[-1].read_text()) if s else None

    def identify_dump(self, text: str) -> tuple[str | None, str, str]:
        """Which drone a dump belongs to: craft name first, then board name."""
        board = re.search(r"^board_name (\S+)", text, re.M)
        craft = re.search(r"^set craft_name = (.+)$", text, re.M)
        b, c = (board.group(1) if board else ""), (craft.group(1).strip() if craft else "")
        ds = self.drones()
        for d in ds:
            if (d.craft_name and d.craft_name == c) or (b and d.board_name == b and not d.craft_name):
                return d.key, b, c
        for d in ds:
            if b and d.board_name == b:
                return d.key, b, c
        return None, b, c

    @locked
    def import_snapshot(self, text: str, note: str = "", key: str | None = None,
                        now: dt.datetime | None = None) -> dict:
        """Save a `version` + `diff all` dump captured elsewhere (browser Web Serial / paste).

        Validates the dump, skips it when nothing changed since the last snapshot, and writes the
        dump plus a changelog block in that drone's note in one commit. The file name and block
        format are pinned by tests/fixtures/golden so other tools can rely on them.
        """
        if len(text) > SNAPSHOT_MAX_CHARS:
            raise BadInput(f"Dump too large ({len(text)} characters); a `diff all` is a few kB.")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if "diff all" not in text or "board_name" not in text:
            raise BadInput(f"No usable CLI output (need `version` + `diff all`; got {len(text)} bytes).")
        found, board, craft = self.identify_dump(text)
        if key:
            self.drone(key)  # 404 if unknown
        else:
            key = found
        if not key:
            raise BadInput(f"Unknown drone: board={board or '?'} craft={craft or '?'}. Pick the drone or add it to fleet.json.")
        prev = self.snapshots(key)
        stamp = (now or dt.datetime.now()).strftime("%Y-%m-%d_%H%M%S")
        rel_dump = f"configs/{key}/{stamp}.txt"
        ver = re.search(r"# Betaflight / \S+ \(\S+\) (\S+)", text)
        ch: list[str] = []
        if prev:
            ch = bfparse.changes(prev[-1].read_text(), text)
            if not ch:
                return {"key": key, "board": board, "craft": craft, "skipped": True, "file": None,
                        "summary": f"no config change since {prev[-1].name}", "changes": []}
        if (self.path / rel_dump).exists():
            raise BadInput(f"{rel_dump} already exists; try again in a second")
        summary = "first snapshot" if not prev else f"{len(ch)} line(s) changed"
        tail = f" — {note.strip()}" if note.strip() else ""
        block = f"- **{stamp[:10]}** snapshot `{stamp}.txt` (BF {ver.group(1) if ver else '?'}): {summary}{tail}\n"
        for line in ch[:40]:
            block += f"    - `{line}`\n"
        if len(ch) > 40:
            # Points at the app's own diff of exactly these two snapshots (the drone page's Config tab).
            # Wording pinned by tests/fixtures/golden/import-block-overflow.md.
            block += f"    - …{len(ch) - 40} more (full diff: `/drone/{key}?tab=config&a={prev[-1].name}&b={stamp}.txt`)\n"
        rel_note = self.drone(key).note
        new_note = add_changelog_text(self.note_text(key), block)
        self.write_files({rel_dump: text, rel_note: new_note}, f"{key}: snapshot {stamp} (fleet-app import)")
        return {"key": key, "board": board, "craft": craft, "skipped": False, "file": f"{stamp}.txt",
                "summary": summary, "changes": ch}

    def standard_switches(self) -> list[tuple[str, str, bool]]:
        p = self.path / "Index.md"
        return bfparse.parse_standard_switches(p.read_text()) if p.exists() else list(bfparse.DEFAULT_STANDARD)

    # ---- git ---------------------------------------------------------------------------------
    @property
    def is_git(self) -> bool:
        return (self.path / ".git").exists()

    def git(self, *args: str) -> subprocess.CompletedProcess:
        # --literal-pathspecs: file names are never treated as glob or pathspec magic
        return subprocess.run(["git", "-C", str(self.path), "--literal-pathspecs", *args], capture_output=True, text=True)

    def _identity(self) -> list[str]:
        if self._git_identity is None:
            name = self.git("config", "user.name").stdout.strip()
            email = self.git("config", "user.email").stdout.strip()
            self._git_identity = [] if (name and email) else ["-c", "user.name=fleet-app", "-c", "user.email=fleet-app@localhost"]
        return self._git_identity

    def rel(self, p: Path | str) -> str:
        p = Path(p)
        if not p.is_absolute():
            return str(p)
        return str(p.resolve().relative_to(self.path))

    def dirty_status(self, rel: str) -> str:
        if not self.is_git:
            return ""
        return self.git("status", "--porcelain", "--untracked-files=all", "--", rel).stdout

    def guard(self, rel: str) -> None:
        """Raise DirtyFile if `rel` has uncommitted changes."""
        st = self.dirty_status(rel)
        if st.strip():
            raise DirtyFile(rel, st)

    def dirty_files(self) -> list[str]:
        if not self.is_git:
            return []
        out = self.git("status", "--porcelain", "-z", "--untracked-files=all").stdout
        return [e[3:] for e in out.split("\0") if len(e) > 3]

    def commit(self, rels: Iterable[str], message: str) -> bool:
        if not self.is_git:
            return False
        rels = list(rels)
        with self.lock:
            self.git("add", "--", *rels)
            r = self.git(*self._identity(), "commit", "-q", "-m", message, "--", *rels)
        return r.returncode == 0

    def _inside(self, rel: str) -> str:
        """`rel` if it names a path inside the vault working tree (not .git, no '..'); else BadInput."""
        rel = str(rel or "").strip()
        parts = Path(rel).parts
        if not parts or Path(rel).is_absolute() or ".." in parts or parts[0] == ".git" or "\0" in rel:
            raise BadInput("bad file")
        return rel

    @locked
    def adopt(self, rel: str) -> bool:
        """Commit pending (editor/manual) changes of ONE file inside the vault so the app may edit it."""
        rel = self._inside(rel)
        p = self.path / rel
        if not p.exists() and not p.is_symlink():
            raise NotFound(rel)
        if p.is_dir() or not p.resolve().is_relative_to(self.path):
            raise BadInput("adopt takes one file inside the vault, not a directory")
        return self.commit([rel], f"fleet-app: adopt pending changes to {rel}")

    @locked
    def write_files(self, changes: dict[str, str | bytes], message: str, remove: Iterable[str] = ()) -> None:
        """Multi-file write under the vault lock: guard all, write each atomically (and delete
        `remove`), commit once. If the commit fails the files stay written and the caller gets an
        error; the dashboard then lists them as uncommitted."""
        remove = list(remove)
        for rel in [*changes, *remove]:
            self._inside(rel)
            self.guard(rel)
        changed = []
        for rel in remove:
            if (self.path / rel).is_file():
                (self.path / rel).unlink()
                changed.append(rel)
        for rel, content in changes.items():
            p = self.path / rel
            data = content if isinstance(content, bytes) else content.encode('utf-8')
            if p.is_file() and p.stat().st_size == len(data) and p.read_bytes() == data:
                continue  # Idempotent writes (e.g. reset twice) need no commit.
            _atomic_write(p, data)
            changed.append(rel)
        if changed and self.is_git and not self.commit(changed, message):
            raise VaultError('Files written but not committed; inspect the vault (Setup lists them) before retrying.')

    def last_commits(self, n: int = 10) -> list[dict]:
        if not self.is_git:
            return []
        r = self.git("log", f"-{n}", "--date=short", "--pretty=%h%x09%ad%x09%s")
        out = []
        for line in r.stdout.splitlines():
            h, d, s = (line.split("\t") + ["", ""])[:3]
            out.append({"hash": h, "date": d, "subject": s})
        return out

    # ---- note edits (surgical) ---------------------------------------------------------------
    @locked
    def toggle_issue(self, key: str, index: int) -> Issue:
        rel = self.drone(key).note
        text = self.note_text(key)
        new, issue = toggle_issue_text(text, index)
        self.write_files({rel: new}, f"fleet-app: {'close' if issue.done else 'reopen'} issue {key}")
        return issue

    @locked
    def add_issue(self, key: str, issue: str) -> None:
        rel = self.drone(key).note
        new = add_issue_text(self.note_text(key), issue)
        self.write_files({rel: new}, f"fleet-app: add issue {key}")

    @locked
    def add_changelog(self, key: str, text: str, date: dt.date | None = None, commit_message: str | None = None) -> str:
        """Insert `- **<date>** <text>` right under `## Changelog` (newest first) and commit the note."""
        rel = self.drone(key).note
        line = changelog_line(text, date)
        new = add_changelog_text(self.note_text(key), line)
        self.write_files({rel: new}, commit_message or f"fleet-app: log {key}")
        return line

    def issues(self, key: str) -> list[Issue]:
        return parse_issues(self.note_text(key))

    def changelog(self, key: str) -> list[ChangelogEntry]:
        return parse_changelog(self.note_text(key))

    # ---- YAML lists --------------------------------------------------------------------------
    def _load_list(self, rel: str) -> CommentedSeq:
        p = self.path / rel
        if not p.exists():
            return CommentedSeq()
        data = yaml_loads(p.read_text())
        if data is None:
            return CommentedSeq()
        if not isinstance(data, list):
            raise VaultError(f"{rel}: expected a YAML list at top level")
        return data

    def _dump_list(self, rel: str, seq: CommentedSeq, header: str | None = None) -> str:
        text = yaml_dumps(seq)
        if header and not (self.path / rel).exists():
            text = header.rstrip("\n") + "\n" + text
        return text

    # parts ---------------------------------------------------------------------------------
    PARTS_HEADER = ("# FPV parts: what's installed on each drone, spares, orders and wishlist.\n"
                    "# status: installed | in_stock | ordered | wishlist | damaged | returned | used\n")

    def parts_raw(self) -> CommentedSeq:
        return self._load_list("parts.yaml")

    def parts(self) -> list[dict]:
        out = []
        for i, p in enumerate(self.parts_raw()):
            d = plain(p)
            d.setdefault("qty", 1)
            d.setdefault("status", "in_stock")
            d.setdefault("category", "other")
            d.setdefault("name", d.get("id", f"part {i}"))
            d["_index"] = i
            d["any_drone"] = d.get("drone") or d.get("for_drone")
            d["total"] = _money(d.get("price")) * _int(d.get("qty"), 1) if d.get("price") is not None else None
            d["tracking_url"] = tracking_url(d.get("tracking"))
            out.append(d)
        return out

    def part(self, pid: str) -> dict:
        for p in self.parts():
            if p.get("id") == pid:
                return p
        raise NotFound(f"part {pid!r} not found")

    def validate_parts(self, seq: CommentedSeq | None = None) -> list[str]:
        """Validate parts.yaml: `drone:` is used for installed *and* in-stock/damaged items
        earmarked to a drone; `for_drone:` for wishlist/ordered; `qty`, `vendor`, `price`, `url`,
        `repair`, `notes`, `components`, `history` are optional."""
        seq = self.parts_raw() if seq is None else seq
        errs: list[str] = []
        ids: set[str] = set()
        keys = set(self.drone_keys())
        for i, p in enumerate(seq):
            where = f"parts[{i}]"
            if not isinstance(p, dict):
                errs.append(f"{where}: not a mapping")
                continue
            pid = p.get("id")
            if not pid:
                errs.append(f"{where}: missing id")
            elif pid in ids:
                errs.append(f"{where}: duplicate id {pid}")
            else:
                ids.add(str(pid))
            if not p.get("name"):
                errs.append(f"{where} ({pid}): missing name")
            st = p.get("status")
            if st not in PART_STATUSES:
                errs.append(f"{where} ({pid}): bad status {st!r}")
            for fld in ("drone", "for_drone"):
                if p.get(fld) and str(p[fld]) not in keys:
                    errs.append(f"{where} ({pid}): {fld} {p[fld]!r} not in fleet.json")
            if "qty" in p and not isinstance(p["qty"], int):
                errs.append(f"{where} ({pid}): qty not an integer")
            if "price" in p and p["price"] is not None and not isinstance(p["price"], (int, float)):
                errs.append(f"{where} ({pid}): price not a number")
            if "components" in p and not isinstance(p["components"], dict):
                errs.append(f"{where} ({pid}): components must be a mapping")
            if "history" in p and not isinstance(p["history"], list):
                errs.append(f"{where} ({pid}): history must be a list")
        return errs

    def _part_entry(self, seq: CommentedSeq, pid: str) -> CommentedMap:
        for p in seq:
            if isinstance(p, dict) and str(p.get("id")) == pid:
                return p
        raise NotFound(f"part {pid!r} not found")

    def save_parts(self, seq: CommentedSeq, message: str, extra: dict[str, str] | None = None) -> None:
        errs = self.validate_parts(seq)
        if errs:
            raise BadInput("; ".join(errs))
        changes = {"parts.yaml": self._dump_list("parts.yaml", seq, self.PARTS_HEADER)}
        changes.update(extra or {})
        self.write_files(changes, message)

    @locked
    def add_part(self, data: dict) -> str:
        seq = self.parts_raw()
        if not (data.get("id") or data.get("name")):
            raise BadInput("part needs an id or name")
        pid = slugify(str(data.get("id") or data.get("name")), 48)
        if any(str(p.get("id")) == pid for p in seq):
            raise BadInput(f"part id {pid} already exists")
        m = CommentedMap()
        m["id"] = pid
        m["name"] = str(data.get("name") or pid)
        m["category"] = str(data.get("category") or "other")
        if _int(data.get("qty"), 1) != 1:
            m["qty"] = _int(data.get("qty"), 1)
        if data.get("drone"):
            m["drone"] = str(data["drone"])
        if data.get("for_drone"):
            m["for_drone"] = str(data["for_drone"])
        if data.get("repair"):
            m["repair"] = str(data["repair"])
        m["status"] = str(data.get("status") or "wishlist")
        for k in ("vendor", "url", "tracking", "notes"):
            if data.get(k):
                m[k] = _http_url(data[k]) if k == "url" else str(data[k])
        if data.get("price") not in (None, ""):
            m["price"] = _money(data["price"])
        if data.get("ordered"):
            m["ordered"] = _date(data["ordered"])
        if data.get("eta"):
            m["eta"] = _date(data["eta"])
        if data.get("components"):
            m["components"] = data["components"]
        seq.append(m)
        self.save_parts(seq, f"fleet-app: add part {pid}")
        return pid

    @locked
    def update_part(self, pid: str, fields: dict) -> None:
        unknown = sorted(str(k) for k in fields if k not in PART_FIELDS and k not in PART_READONLY)
        if unknown:
            raise BadInput(f"unknown part field(s): {', '.join(unknown)}. Editable: {', '.join(PART_FIELDS)}")
        seq = self.parts_raw()
        p = self._part_entry(seq, pid)
        for k, v in fields.items():
            if k in PART_READONLY:
                continue
            if v in (None, ""):
                if k in p and k not in ("name", "status", "category"):
                    del p[k]
                continue
            if k == "qty":
                p[k] = _int(v, 1)
            elif k == "price":
                p[k] = _money(v)
            elif k in ("ordered", "eta", "bought", "received"):
                p[k] = _date(v)
            elif k == "components":
                if not isinstance(v, dict):
                    raise BadInput("components must be a mapping of setting → value")
                p[k] = v
            elif k == "url":
                p[k] = _http_url(v)
            elif isinstance(v, (dict, list)):
                raise BadInput(f"{k} must be plain text")
            else:
                p[k] = str(v).strip()
        self.save_parts(seq, f"fleet-app: edit part {pid}")

    @locked
    def set_component_settings(self, pid: str, components: dict) -> None:
        seq = self.parts_raw()
        p = self._part_entry(seq, pid)
        comp = p.get("components")
        if not isinstance(comp, dict):
            comp = CommentedMap()
            p["components"] = comp
        for k, v in components.items():
            if v in (None, ""):
                comp.pop(k, None)
            else:
                comp[k] = v
        if not comp:
            del p["components"]
        self.save_parts(seq, f"fleet-app: component settings {pid}")

    @locked
    def receive_part(self, pid: str) -> None:
        seq = self.parts_raw()
        p = self._part_entry(seq, pid)
        p["status"] = "in_stock"
        p["received"] = today()
        self.save_parts(seq, f"fleet-app: received part {pid}")

    @locked
    def install_part(self, pid: str, drone: str, note: str = "") -> None:
        """ordered/in_stock → installed on <drone>; keeps a history line and appends a changelog
        line to the drone note (the same format as a manual changelog entry), all in one commit."""
        seq = self.parts_raw()
        p = self._part_entry(seq, pid)
        d = self.drone(drone)
        prev = str(p.get("drone") or p.get("for_drone") or "spares")
        _history(p, prev, drone, note or "installed")
        p["status"] = "installed"
        p["drone"] = drone
        if "for_drone" in p:
            del p["for_drone"]
        line = changelog_line(f"Installed {p.get('name', pid)} (`{pid}`)" + (f" — {note}" if note else ""))
        note_text = add_changelog_text(self.note_text(drone), line)
        self.save_parts(seq, f"fleet-app: install {pid} on {drone}", extra={d.note: note_text})

    @locked
    def move_part(self, pid: str, to: str, note: str = "") -> None:
        """Move between drones or to spares ('' / 'spares'); keeps `history`."""
        seq = self.parts_raw()
        p = self._part_entry(seq, pid)
        prev = str(p.get("drone") or p.get("for_drone") or "spares")
        extra: dict[str, str] = {}
        if to in ("", "spares", None):
            _history(p, prev, "spares", note or "removed")
            p.pop("drone", None)
            p.pop("for_drone", None)
            if p.get("status") == "installed":
                p["status"] = "in_stock"
            msg = f"fleet-app: move {pid} to spares"
            if prev in self.drone_keys():
                extra[self.drone(prev).note] = add_changelog_text(self.note_text(prev), changelog_line(f"Removed {p.get('name', pid)} (`{pid}`) → spares" + (f" — {note}" if note else "")))
        else:
            d = self.drone(to)
            _history(p, prev, to, note or "moved")
            p["drone"] = to
            p.pop("for_drone", None)
            msg = f"fleet-app: move {pid} to {to}"
            extra[d.note] = add_changelog_text(self.note_text(to), changelog_line(f"Moved in {p.get('name', pid)} (`{pid}`) from {prev}" + (f" — {note}" if note else "")))
            if prev in self.drone_keys() and prev != to:
                extra[self.drone(prev).note] = add_changelog_text(self.note_text(prev), changelog_line(f"Moved out {p.get('name', pid)} (`{pid}`) → {to}" + (f" — {note}" if note else "")))
        self.save_parts(seq, msg, extra=extra)

    def bom(self, key: str) -> dict[str, list[dict]]:
        """Build sheet: parts with drone==key grouped by status, plus planned (for_drone)."""
        groups: dict[str, list[dict]] = {"installed": [], "in_stock": [], "damaged": [], "other": [], "planned": []}
        for p in self.parts():
            if p.get("drone") == key:
                groups.get(p["status"], groups["other"]).append(p)
            elif p.get("for_drone") == key:
                groups["planned"].append(p)
        return groups

    def spend(self) -> dict:
        """Sum of part prices by drone (installed/earmarked), planned (for_drone) and by repair."""
        by_drone: dict[str, dict] = {}
        by_repair: dict[str, float] = {}
        for p in self.parts():
            t = p.get("total")
            if t is None:
                continue
            key = p.get("drone") or p.get("for_drone") or "unassigned"
            bucket = by_drone.setdefault(key, {"spent": 0.0, "planned": 0.0, "n": 0})
            bucket["n"] += 1
            if p["status"] in ("wishlist", "ordered"):
                bucket["planned"] += t
            else:
                bucket["spent"] += t
            if p.get("repair"):
                by_repair[str(p["repair"])] = by_repair.get(str(p["repair"]), 0.0) + t
        return {"by_drone": by_drone, "by_repair": by_repair}

    # batteries ----------------------------------------------------------------------------
    BATTERIES_HEADER = ("# Battery packs. id = the label written on the pack.\n"
                        "# status: active | storage | retired | damaged ; chemistry: lipo | lihv | liion\n"
                        "# ir_mohm: [{date, cells: [..]}] from the charger; events: [{date, event}] (charged|storage|flown)\n")

    def batteries_raw(self) -> CommentedSeq:
        return self._load_list("batteries.yaml")

    def batteries(self) -> list[dict]:
        out = []
        for b in self.batteries_raw():
            d = plain(b)
            d.setdefault("status", "active")
            d.setdefault("chemistry", "lipo")
            d.setdefault("cycles", 0)
            d.setdefault("drones", [])
            d["last_ir"] = (d.get("ir_mohm") or [None])[-1]
            d["ir_flags"] = ir_flags(d["last_ir"]["cells"], d["chemistry"]) if d["last_ir"] else []
            d["care"] = battery_care(d)
            out.append(d)
        return out

    def battery(self, bid: str) -> dict:
        for b in self.batteries():
            if str(b.get("id")) == bid:
                return b
        raise NotFound(f"battery {bid!r} not found")

    def _battery_entry(self, seq: CommentedSeq, bid: str) -> CommentedMap:
        for b in seq:
            if isinstance(b, dict) and str(b.get("id")) == bid:
                return b
        raise NotFound(f"battery {bid!r} not found")

    def save_batteries(self, seq: CommentedSeq, message: str, extra: dict[str, str] | None = None) -> None:
        changes = {"batteries.yaml": self._dump_list("batteries.yaml", seq, self.BATTERIES_HEADER)}
        changes.update(extra or {})
        self.write_files(changes, message)

    @locked
    def add_battery(self, data: dict) -> str:
        seq = self.batteries_raw()
        bid = str(data.get("id") or "").strip()
        if not bid:
            raise BadInput("battery needs an id (the label on the pack)")
        if any(str(b.get("id")) == bid for b in seq):
            raise BadInput(f"battery {bid} already exists")
        m = CommentedMap()
        m["id"] = bid
        m["cells"] = _int(data.get("cells"), 4)
        m["capacity_mah"] = _int(data.get("capacity_mah"), 0)
        m["chemistry"] = str(data.get("chemistry") or "lipo")
        if data.get("brand"):
            m["brand"] = str(data["brand"])
        if data.get("bought"):
            m["bought"] = _date(data["bought"])
        m["status"] = str(data.get("status") or "active")
        drones = data.get("drones") or []
        if isinstance(drones, str):
            drones = [x.strip() for x in drones.split(",") if x.strip()]
        m["drones"] = CommentedSeq(drones)
        m["drones"].fa.set_flow_style()
        m["cycles"] = _int(data.get("cycles"), 0)
        m["ir_mohm"] = CommentedSeq()
        m["notes"] = str(data.get("notes") or "")
        seq.append(m)
        self.save_batteries(seq, f"fleet-app: add battery {bid}")
        return bid

    @locked
    def add_ir(self, bid: str, cells: list[float], date: dt.date | None = None) -> None:
        seq = self.batteries_raw()
        b = self._battery_entry(seq, bid)
        n = int(b.get("cells", len(cells)))
        if len(cells) != n:
            raise BadInput(f"expected {n} cell readings, got {len(cells)}")
        if "ir_mohm" not in b or b["ir_mohm"] is None:
            b["ir_mohm"] = CommentedSeq()
        entry = CommentedMap()
        entry["date"] = date or today()
        entry["cells"] = CommentedSeq([float(c) for c in cells])
        entry["cells"].fa.set_flow_style()
        entry.fa.set_flow_style()
        b["ir_mohm"].append(entry)
        self.save_batteries(seq, f"fleet-app: IR reading {bid}")

    @locked
    def set_battery_status(self, bid: str, status: str) -> None:
        if status not in BATTERY_STATUSES:
            raise BadInput(f"bad battery status {status!r}")
        seq = self.batteries_raw()
        b = self._battery_entry(seq, bid)
        b["status"] = status
        self.save_batteries(seq, f"fleet-app: battery {bid} → {status}")

    @locked
    def add_battery_event(self, bid: str, event: str, date: dt.date | None = None) -> None:
        if event not in BATTERY_EVENTS:
            raise BadInput(f"bad event {event!r}")
        seq = self.batteries_raw()
        b = self._battery_entry(seq, bid)
        _battery_event(b, event, date)
        self.save_batteries(seq, f"fleet-app: battery {bid} {event}")

    @locked
    def update_battery(self, bid: str, fields: dict) -> None:
        seq = self.batteries_raw()
        b = self._battery_entry(seq, bid)
        for k, v in fields.items():
            if k in ("id",):
                continue
            if v in (None, ""):
                continue
            if k in ("cells", "capacity_mah", "cycles"):
                b[k] = _int(v, 0)
            elif k == "bought":
                b[k] = _date(v)
            elif k == "drones":
                lst = [x.strip() for x in str(v).split(",") if x.strip()] if isinstance(v, str) else list(v)
                b[k] = CommentedSeq(lst)
                b[k].fa.set_flow_style()
            else:
                b[k] = str(v).strip()
        self.save_batteries(seq, f"fleet-app: edit battery {bid}")

    # sites --------------------------------------------------------------------------------
    SITES_HEADER = "# Flying sites: name, coords, rules/permits, last flown.\n"

    def sites_raw(self) -> CommentedSeq:
        return self._load_list("sites.yaml")

    def sites(self) -> list[dict]:
        return [plain(s) for s in self.sites_raw()]

    def site(self, sid: str) -> dict:
        for s in self.sites():
            if str(s.get("id")) == sid:
                return s
        raise NotFound(f"site {sid!r} not found")

    def save_sites(self, seq: CommentedSeq, message: str) -> None:
        self.write_files({"sites.yaml": self._dump_list("sites.yaml", seq, self.SITES_HEADER)}, message)

    @locked
    def add_site(self, data: dict) -> str:
        seq = self.sites_raw()
        sid = slugify(str(data.get("id") or data.get("name") or ""))
        if not sid or sid == "x":
            raise BadInput("site needs a name")
        if any(str(s.get("id")) == sid for s in seq):
            raise BadInput(f"site {sid} already exists")
        m = CommentedMap()
        m["id"] = sid
        m["name"] = str(data.get("name") or sid)
        if data.get("lat") not in (None, ""):
            m["lat"] = float(data["lat"])
        if data.get("lon") not in (None, ""):
            m["lon"] = float(data["lon"])
        for k in ("rules", "permit", "notes"):
            if data.get(k):
                m[k] = str(data[k])
        m["last_flown"] = _date(data["last_flown"]) if data.get("last_flown") else None
        seq.append(m)
        self.save_sites(seq, f"fleet-app: add site {sid}")
        return sid

    @locked
    def update_site(self, sid: str, fields: dict) -> None:
        seq = self.sites_raw()
        s = next((x for x in seq if str(x.get("id")) == sid), None)
        if s is None:
            raise NotFound(f"site {sid!r} not found")
        for k, v in fields.items():
            if k == "id":
                continue
            if v in (None, ""):
                if k in s and k != "name":
                    del s[k]
                continue
            if k in ("lat", "lon"):
                s[k] = float(v)
            elif k == "last_flown":
                s[k] = _date(v)
            else:
                s[k] = str(v).strip()
        self.save_sites(seq, f"fleet-app: edit site {sid}")

    # repairs -------------------------------------------------------------------------------
    def repairs(self, status: str | None = None, drone: str | None = None) -> list[Repair]:
        d = self.path / "repairs"
        out = []
        if d.exists():
            for p in sorted(d.glob("R-*.md")):
                r = self._read_repair(p)
                if status and r.status != status:
                    continue
                if drone and r.drone != drone:
                    continue
                out.append(r)
        return out

    def open_repairs(self, drone: str | None = None) -> list[Repair]:
        return [r for r in self.repairs(drone=drone) if r.is_open]

    def _read_repair(self, p: Path) -> Repair:
        fm, body = split_front_matter(p.read_text())
        meta = yaml_loads(fm) if fm else CommentedMap()
        if meta is None:
            meta = CommentedMap()
        return Repair(str(meta.get("id") or p.stem), p, meta, body)

    def repair(self, rid: str) -> Repair:
        if not re.fullmatch(r"R-\d{4,}", rid):
            raise NotFound(f"bad repair id {rid!r}")
        p = self.path / "repairs" / f"{rid}.md"
        if not p.exists():
            raise NotFound(f"repair {rid} not found")
        return self._read_repair(p)

    def next_repair_id(self) -> str:
        nums = [int(r.id.split("-")[1]) for r in self.repairs() if re.fullmatch(r"R-\d+", r.id)]
        return f"R-{(max(nums) + 1 if nums else 1):04d}"

    def _save_repair(self, r: Repair, message: str, extra: dict[str, str] | None = None) -> None:
        text = join_front_matter(yaml_dumps(r.meta), r.body)
        changes = {self.rel(r.path): text}
        changes.update(extra or {})
        self.write_files(changes, message)

    @locked
    def new_repair(self, drone: str, title: str, status: str = "open", parts: list[str] | None = None,
                   symptoms: str = "", opened: dt.date | None = None, log: str = "") -> str:
        if drone not in self.drone_keys():
            raise BadInput(f"unknown drone {drone!r}")
        if status not in REPAIR_STATUSES:
            raise BadInput(f"bad status {status!r}")
        title = title.strip()
        if not title:
            raise BadInput("title required")
        rid = self.next_repair_id()
        meta = CommentedMap()
        meta["id"] = rid
        meta["drone"] = drone
        meta["title"] = title
        meta["status"] = status
        meta["opened"] = opened or today()
        meta["closed"] = None
        meta["parts"] = CommentedSeq(parts or [])
        meta["parts"].fa.set_flow_style()
        body = "## Symptoms\n" + (symptoms.strip() + "\n" if symptoms.strip() else "") + "\n## Measurements\n\n## Log\n"
        if log.strip():
            body += changelog_line(log)
        body += "\n## Resolution\n"
        r = Repair(rid, self.path / "repairs" / f"{rid}.md", meta, body)
        self._save_repair(r, f"fleet-app: open repair {rid} {drone}")
        return rid

    @locked
    def set_repair_status(self, rid: str, status: str) -> None:
        if status not in REPAIR_STATUSES:
            raise BadInput(f"bad status {status!r}")
        r = self.repair(rid)
        old = r.status
        r.meta["status"] = status
        if status in ("closed", "wontfix"):
            r.meta["closed"] = today()
        elif old in ("closed", "wontfix"):
            r.meta["closed"] = None
        r.body = append_log_text(r.body, changelog_line(f"status {old} → {status}"))
        self._save_repair(r, f"fleet-app: repair {rid} {status} {r.drone}")

    @locked
    def append_repair_log(self, rid: str, text: str, date: dt.date | None = None) -> None:
        text = text.strip()
        if not text:
            raise BadInput("empty log text")
        r = self.repair(rid)
        r.body = append_log_text(r.body, changelog_line(text, date))
        self._save_repair(r, f"fleet-app: repair log {rid} {r.drone}")

    @locked
    def add_measurement(self, rid: str, label: str, value: str, unit: str = "") -> None:
        label, value, unit = label.strip(), value.strip(), unit.strip()
        if not label or not value:
            raise BadInput("label and value required")
        r = self.repair(rid)
        r.body = append_log_text(r.body, changelog_line(f"measurement: {label} = {value}{(' ' + unit) if unit else ''}"))
        self._save_repair(r, f"fleet-app: repair measurement {rid} {r.drone}")

    @locked
    def link_repair_part(self, rid: str, pid: str, unlink: bool = False) -> None:
        r = self.repair(rid)
        self.part(pid)  # must exist
        parts = r.meta.get("parts")
        if parts is None:
            parts = CommentedSeq()
            parts.fa.set_flow_style()
            r.meta["parts"] = parts
        if unlink:
            if pid in parts:
                parts.remove(pid)
        elif pid not in parts:
            parts.append(pid)
        self._save_repair(r, f"fleet-app: repair {rid} {'unlink' if unlink else 'link'} part {pid}")

    @locked
    def set_repair_title(self, rid: str, title: str) -> None:
        r = self.repair(rid)
        r.meta["title"] = title.strip() or r.title
        self._save_repair(r, f"fleet-app: repair {rid} retitle")

    # flights -------------------------------------------------------------------------------
    def flights(self, drone: str | None = None) -> list[dict]:
        root = self.path / "flights"
        out = []
        if not root.exists():
            return out
        for fy in root.glob("*/*/flight.yaml"):
            key = fy.parent.parent.name
            if drone and key != drone:
                continue
            d = plain(yaml_loads(fy.read_text()) or {})
            d["drone"] = d.get("drone") or key
            d["dir"] = fy.parent.name
            d["rel"] = str(fy.parent.relative_to(self.path))
            d["files"] = sorted(x.name for x in fy.parent.iterdir() if x.name != "flight.yaml")
            out.append(d)
        out.sort(key=lambda f: f["dir"], reverse=True)
        return out

    def flight(self, drone: str, dirname: str) -> dict:
        for f in self.flights(drone):
            if f["dir"] == dirname:
                return f
        raise NotFound("flight not found")

    def flight_file(self, drone: str, dirname: str, name: str) -> Path:
        """A file stored with a flight. Drone first, then plain names, then the resolved path must
        sit directly in that flight's own folder."""
        base = self._drone_dir("flights", drone)
        if not self._plain_name(dirname) or not self._plain_name(name):
            raise NotFound("file not found")
        d = base / dirname
        p = d / name
        if p.is_symlink() or not p.is_file() or d.resolve().parent != base or p.resolve().parent != d.resolve():
            raise NotFound("file not found")
        return p

    @locked
    def add_flight(self, drone: str, battery: str | None, duration_s: int, site: str | None, outcome: str,
                   notes: str = "", date: dt.datetime | None = None, attachments: dict[str, bytes] | None = None) -> dict:
        """Quick flight log: writes flight.yaml, bumps the pack's cycles and the site's last_flown,
        all in one commit. Attachments are log files only and can never replace flight.yaml."""
        if drone not in self.drone_keys():
            raise BadInput(f"unknown drone {drone!r}")
        if outcome not in FLIGHT_OUTCOMES:
            raise BadInput(f"bad outcome {outcome!r}")
        when = date or dt.datetime.now()
        stamp = when.strftime("%Y-%m-%d_%H%M%S")
        slug = slugify(f"{site or ''}-{outcome}", 30)
        rel_dir = f"flights/{drone}/{stamp}-{slug}"
        fl = CommentedMap()
        fl["date"] = when.replace(microsecond=0).isoformat(sep=" ")
        fl["drone"] = drone
        fl["battery"] = battery or None
        fl["duration_s"] = int(duration_s)
        fl["site"] = site or None
        fl["outcome"] = outcome
        fl["notes"] = notes.strip()
        changes: dict[str, str | bytes] = {f"{rel_dir}/flight.yaml": yaml_dumps(fl)}
        for name, data in (attachments or {}).items():
            safe = _safe_name(name)
            if Path(safe).suffix.lower() not in FLIGHT_EXT:   # also keeps flight.yaml itself out of reach
                raise BadInput("Unsupported log file type (use .bbl, .bfl, .txt or .csv)")
            if len(data) > UPLOAD_MAX_BYTES:
                raise BadInput(f"Attachment larger than {UPLOAD_MAX_BYTES // (1024 * 1024)} MB")
            if f"{rel_dir}/{safe}" in changes:
                raise BadInput(f"Two attachments are both named {safe}")
            changes[f"{rel_dir}/{safe}"] = data
        if battery:
            seq = self.batteries_raw()
            b = self._battery_entry(seq, battery)
            b["cycles"] = int(b.get("cycles") or 0) + 1
            _battery_event(b, "flown", when.date())
            changes["batteries.yaml"] = self._dump_list("batteries.yaml", seq, self.BATTERIES_HEADER)
        if site:
            sseq = self.sites_raw()
            s = next((x for x in sseq if str(x.get("id")) == site or str(x.get("name")) == site), None)
            if s is not None:
                s["last_flown"] = when.date()
                changes["sites.yaml"] = self._dump_list("sites.yaml", sseq, self.SITES_HEADER)
        self.write_files(changes, f"fleet-app: flight {drone} {outcome}")
        return {"rel": rel_dir, "dir": rel_dir.rsplit("/", 1)[1], "drone": drone, "outcome": outcome,
                "battery": battery, "site": site, "duration_s": int(duration_s), "notes": notes, "date": fl["date"]}

    # checklists ----------------------------------------------------------------------------
    def checklist(self, drone: str) -> dict:
        self.drone(drone)
        p = self.path / "checklists" / f"{drone}.yaml"
        if p.is_file():
            data = plain(yaml_loads(p.read_text()) or {})
            data["_exists"] = True
        else:
            data = {"commissioning": [{"item": i, "done": False} for i in COMMISSIONING_ITEMS],
                    "preflight": [{"item": i, "done": False} for i in PREFLIGHT_ITEMS], "_exists": False}
        for k in ("commissioning", "preflight"):
            data.setdefault(k, [])
        data["commissioning_done"] = all(i.get("done") for i in data["commissioning"]) and bool(data["commissioning"])
        data["commissioning_count"] = sum(1 for i in data["commissioning"] if i.get("done"))
        return data

    def flight_ready(self, drone: str) -> str:
        """'ready' | 'not-ready' | 'unrecorded'."""
        c = self.checklist(drone)
        if not c["_exists"]:
            return "unrecorded"
        return "ready" if c["commissioning_done"] else "not-ready"

    def _checklist_raw(self, drone: str) -> CommentedMap:
        self.drone(drone)   # 404 for an unknown key before any path is built from it
        p = self.path / "checklists" / f"{drone}.yaml"
        if p.is_file():
            data = yaml_loads(p.read_text())
            if isinstance(data, dict):
                return data
        m = CommentedMap()
        m["commissioning"] = CommentedSeq([CommentedMap([("item", i), ("done", False)]) for i in COMMISSIONING_ITEMS])
        m["preflight"] = CommentedSeq([CommentedMap([("item", i), ("done", False)]) for i in PREFLIGHT_ITEMS])
        return m

    @locked
    def toggle_checklist(self, drone: str, which: str, index: int) -> None:
        if which not in ("commissioning", "preflight"):
            raise BadInput("bad checklist")
        self.drone(drone)
        data = self._checklist_raw(drone)
        items = data.get(which) or []
        if index < 0 or index >= len(items):
            raise NotFound("checklist item not found")
        it = items[index]
        it["done"] = not bool(it.get("done"))
        if it["done"]:
            it["date"] = today()
        else:
            it.pop("date", None)
        self.write_files({f"checklists/{drone}.yaml": yaml_dumps(data)}, f"fleet-app: checklist {drone} {which}")

    @locked
    def add_checklist_item(self, drone: str, which: str, text: str) -> None:
        if which not in ("commissioning", "preflight"):
            raise BadInput("bad checklist")
        text = text.strip()
        if not text:
            raise BadInput("empty item")
        data = self._checklist_raw(drone)
        if which not in data:
            data[which] = CommentedSeq()
        data[which].append(CommentedMap([("item", text), ("done", False)]))
        self.write_files({f"checklists/{drone}.yaml": yaml_dumps(data)}, f"fleet-app: checklist {drone} add")

    @locked
    def reset_preflight(self, drone: str) -> None:
        data = self._checklist_raw(drone)
        for it in data.get("preflight") or []:
            it["done"] = False
            it.pop("date", None)
        data["preflight_reset"] = dt.datetime.now().replace(microsecond=0).isoformat(sep=" ")
        self.write_files({f"checklists/{drone}.yaml": yaml_dumps(data)}, f"fleet-app: checklist {drone} preflight reset")

    # photos --------------------------------------------------------------------------------
    def photos(self, drone: str) -> list[str]:
        d = self._drone_dir("photos", drone)
        return sorted(p.name for p in d.iterdir() if p.is_file() and not p.is_symlink()) if d.is_dir() else []

    def photo_file(self, drone: str, name: str) -> Path:
        """An uploaded photo. Drone first, then a plain name, then the resolved path must sit
        directly in photos/<drone>/."""
        base = self._drone_dir("photos", drone)
        if not self._plain_name(name):
            raise NotFound("photo not found")
        p = base / name
        if p.is_symlink() or not p.is_file() or p.resolve().parent != base:
            raise NotFound("photo not found")
        return p

    def photo_captions(self, drone: str) -> dict:
        self.drone(drone)
        path = self.path / 'photo-captions' / f'{drone}.json'
        return json.loads(path.read_text()) if path.is_file() else {}

    @locked
    def add_photo(self, drone: str, filename: str, data: bytes, repair: str | None = None, caption: str = "") -> str:
        self.drone(drone)
        if Path(_safe_name(filename)).suffix.lower() not in PHOTO_EXT:
            raise BadInput("Choose a raster image (jpg, png, gif, webp or avif)")
        if not data:
            raise BadInput("empty upload")
        if len(data) > UPLOAD_MAX_BYTES:
            raise BadInput(f"Photo larger than {UPLOAD_MAX_BYTES // (1024 * 1024)} MB")
        name = f"{now_stamp()}-{_safe_name(filename)}"
        rel = f"photos/{drone}/{name}"
        if (self.path / rel).exists():
            raise BadInput('Photo name collision; retry in a second')
        changes: dict[str, str | bytes] = {rel: data}
        if caption:
            captions = self.photo_captions(drone)
            captions[name] = caption
            changes[f'photo-captions/{drone}.json'] = json.dumps(captions, indent=2, ensure_ascii=False) + '\n'
        if repair:
            r = self.repair(repair)
            r.body = append_log_text(r.body, changelog_line(f"photo `{rel}`" + (f" — {caption}" if caption else "")))
            changes[self.rel(r.path)] = join_front_matter(yaml_dumps(r.meta), r.body)
        self.write_files(changes, f"fleet-app: photo {drone}" + (f" {repair}" if repair else ""))
        return rel

    # reference docs (pinouts, wiring diagrams, manuals…) on a part or a drone ------------------
    # Layout: docs/<parts|drones>/<id>/<stamp>-<name> + docs/<parts|drones>/<id>/docs.yaml (metadata list).
    def _doc_dir(self, kind: str, owner: str) -> str:
        if kind not in DOC_KINDS:
            raise NotFound(f"unknown doc owner type {kind!r}")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", owner or "") or ".." in owner:
            raise NotFound(f"{DOC_KINDS[kind]} {owner!r} not found")
        self.part(owner) if kind == "parts" else self.drone(owner)  # 404 if unknown
        return f"docs/{kind}/{owner}"

    def docs(self, kind: str, owner: str, type: str | None = None) -> list[dict]:
        rel = self._doc_dir(kind, owner)
        if type and type not in DOC_TYPES:
            raise BadInput(f"type must be one of: {', '.join(DOC_TYPES)}")
        out = []
        for e in self._load_list(f"{rel}/docs.yaml"):
            d = plain(e)
            if type and d.get("type") != type:
                continue
            suffix = Path(str(d.get("file", ""))).suffix.lower()
            d.update(kind=kind, owner=owner, path=f"{rel}/{d.get('file')}", media=DOC_MEDIA.get(suffix, ""),
                     is_image=DOC_MEDIA.get(suffix, "").startswith("image/"))
            out.append(d)
        return out

    def doc(self, kind: str, owner: str, doc_id: str) -> dict:
        for d in self.docs(kind, owner):
            if d.get("id") == doc_id:
                return d
        raise NotFound(f"doc {doc_id!r} not found")

    def doc_file(self, kind: str, owner: str, doc_id: str) -> Path:
        """Path of a stored doc. Looked up through the metadata, so only uploaded files are reachable."""
        d = self.doc(kind, owner, doc_id)
        name = str(d.get("file") or "")
        base = (self.path / self._doc_dir(kind, owner)).resolve()
        p = (base / name).resolve()
        if not name or Path(name).name != name or p.parent != base or not p.is_file() or p.is_symlink():
            raise NotFound(f"doc {doc_id!r} file missing")
        return p

    @locked
    def add_doc(self, kind: str, owner: str, filename: str, data: bytes, type: str = "other", caption: str = "",
                source_url: str = "", revision_note: str = "") -> dict:
        rel = self._doc_dir(kind, owner)
        type = (type or "other").strip()
        if type not in DOC_TYPES:
            raise BadInput(f"type must be one of: {', '.join(DOC_TYPES)}")
        base = Path((filename or "").replace("\\", "/")).name
        suffix = Path(base).suffix.lower()
        stem = _safe_name(Path(base).stem)[:60]
        if suffix not in DOC_MEDIA:
            raise BadInput("Unsupported file type (use png, jpg, webp, gif, avif, pdf, txt or md)")
        if not data:
            raise BadInput("empty upload")
        if len(data) > DOC_MAX_BYTES:
            raise BadInput(f"Doc larger than {DOC_MAX_BYTES // (1024 * 1024)} MB")
        if not _doc_content_ok(suffix, data):
            raise BadInput(f"File content does not look like {suffix}")
        source_url = (source_url or "").strip()
        if source_url and not re.match(r"https?://\S+$", source_url, re.I):
            raise BadInput("source_url must be an http(s) URL")
        name = f"{now_stamp()}-{stem}{suffix}"
        if (self.path / rel / name).exists():
            raise BadInput("Doc name collision; retry in a second")
        seq = self._load_list(f"{rel}/docs.yaml")
        m = CommentedMap()
        m["id"] = name
        m["file"] = name
        m["type"] = type
        m["name"] = base[:120]
        for k, val in (("caption", caption), ("revision_note", revision_note), ("source_url", source_url)):
            if (val or "").strip():
                m[k] = val.strip()
        m["size"] = len(data)
        m["added"] = today()
        seq.append(m)
        self.write_files({f"{rel}/{name}": data, f"{rel}/docs.yaml": yaml_dumps(seq)},
                         f"fleet-app: add {type} doc for {DOC_KINDS[kind]} {owner}: {name}")
        return self.doc(kind, owner, name)

    @locked
    def delete_doc(self, kind: str, owner: str, doc_id: str) -> None:
        """Remove the file and its metadata in one commit (git history keeps both)."""
        rel = self._doc_dir(kind, owner)
        d = self.doc(kind, owner, doc_id)
        seq = self._load_list(f"{rel}/docs.yaml")
        for i, e in enumerate(seq):
            if str(e.get("id")) == doc_id:
                del seq[i]
                break
        name = Path(str(d.get("file") or "")).name
        self.write_files({f"{rel}/docs.yaml": yaml_dumps(seq) if len(seq) else "[]\n"},
                         f"fleet-app: delete doc for {DOC_KINDS[kind]} {owner}: {doc_id}",
                         remove=[f"{rel}/{name}"] if name else [])

    def drone_docs(self, key: str, type: str | None = None) -> dict:
        """Drone-level docs plus the docs of every part on / earmarked for the drone, grouped by part."""
        groups = []
        for p in self.parts():
            pid = str(p.get("id") or "")
            if p.get("any_drone") != key or not (self.path / "docs" / "parts" / pid / "docs.yaml").is_file():
                continue
            ds = self.docs("parts", pid, type)
            if ds:
                groups.append({"id": pid, "name": p["name"], "category": p["category"], "status": p["status"], "docs": ds})
        order = {"fc": 0, "esc": 1}
        groups.sort(key=lambda g: order.get(g["category"], 2))
        return {"drone": self.docs("drones", key, type), "parts": groups}

    # radio backups (list only) -------------------------------------------------------------
    def radio_backups(self) -> list[dict]:
        d = self.path / "radio-backups"
        out = []
        if d.exists():
            for p in sorted(d.iterdir(), reverse=True):
                if p.is_dir():
                    out.append({"name": p.name, "files": sum(1 for _ in p.rglob("*") if _.is_file())})
        return out

    # file signature for the index --------------------------------------------------------
    def signature(self) -> tuple[int, int]:
        """(file count, max mtime ns) over indexed files; cheap for a small vault."""
        n, mx = 0, 0
        for p in self.indexable_files():
            n += 1
            try:
                mx = max(mx, p.stat().st_mtime_ns)
            except FileNotFoundError:
                pass
        return n, mx

    def indexable_files(self) -> list[Path]:
        files = list(self.notes())
        for rel in ("parts.yaml", "batteries.yaml", "sites.yaml", "fleet.json"):
            p = self.path / rel
            if p.exists():
                files.append(p)
        files += sorted((self.path / "repairs").glob("R-*.md")) if (self.path / "repairs").exists() else []
        files += sorted((self.path / "flights").glob("*/*/flight.yaml")) if (self.path / "flights").exists() else []
        files += sorted((self.path / "checklists").glob("*.yaml")) if (self.path / "checklists").exists() else []
        return files


# --- small helpers ---------------------------------------------------------------------------


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def _money(v: Any) -> float:
    try:
        return round(float(str(v).replace("$", "").replace(",", "").strip()), 2)
    except (TypeError, ValueError):
        return 0.0


def _date(v: Any) -> dt.date:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return dt.date.fromisoformat(str(v).strip()[:10])
    except ValueError as e:
        raise BadInput(f"bad date {v!r}") from e


def _http_url(v: Any) -> str:
    """Links are rendered as hrefs, so only http(s) is ever stored (no javascript:, data:, file: …)."""
    s = str(v).strip()
    if not re.fullmatch(r"https?://\S+", s, re.I):
        raise BadInput("url must be an http(s) URL")
    return s


def _safe_name(name: str) -> str:
    name = Path(name).name
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "file"
    return name[:80]


def _doc_content_ok(suffix: str, data: bytes) -> bool:
    """Cheap signature check so a mislabeled upload is refused instead of stored as a doc that never draws."""
    if suffix == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix in (".jpg", ".jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if suffix == ".gif":
        return data[:6] in (b"GIF87a", b"GIF89a")
    if suffix == ".webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if suffix == ".avif":
        return data[4:8] == b"ftyp"
    if suffix == ".pdf":
        return data.startswith(b"%PDF-")
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _history(p: CommentedMap, frm: str, to: str, note: str) -> None:
    h = p.get("history")
    if not isinstance(h, list):
        h = CommentedSeq()
        p["history"] = h
    e = CommentedMap()
    e["date"] = today()
    e["from"] = frm
    e["to"] = to
    e["note"] = note
    e.fa.set_flow_style()
    h.append(e)


def _battery_event(b: CommentedMap, event: str, date: dt.date | None) -> None:
    ev = b.get("events")
    if not isinstance(ev, list):
        ev = CommentedSeq()
        b["events"] = ev
    e = CommentedMap()
    e["date"] = date or today()
    e["event"] = event
    e.fa.set_flow_style()
    ev.append(e)


def tracking_url(num: Any) -> str | None:
    """Carrier link by tracking-number pattern."""
    if not num:
        return None
    n = str(num).replace(" ", "").upper()
    if re.fullmatch(r"TBA\d{9,15}", n):
        return "https://track.amazon.com/tracking/" + n
    if re.fullmatch(r"1Z[0-9A-Z]{16}", n):
        return "https://www.ups.com/track?tracknum=" + n
    if re.fullmatch(r"(9[2-5]\d{20,24}|[A-Z]{2}\d{9}US)", n):
        return "https://tools.usps.com/go/TrackConfirmAction?tLabels=" + n
    if re.fullmatch(r"(\d{12}|\d{15}|\d{20,22})", n):
        return "https://www.fedex.com/fedextrack/?trknbr=" + n
    if re.fullmatch(r"\d{10}|JD\d{18}|[A-Z]{3}\d{7}", n):
        return "https://www.dhl.com/en/express/tracking.html?AWB=" + n
    return None


def ir_flags(cells: list[float] | None, chemistry: str = "lipo") -> list[bool]:
    """Highlight any cell > 1.5× the pack median, or > 25 mΩ for LiPo."""
    if not cells:
        return []
    vals = [float(c) for c in cells]
    s = sorted(vals)
    n = len(s)
    median = s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2
    limit = 25.0 if chemistry in ("lipo", "lihv") else 60.0
    return [v > 1.5 * median or v > limit for v in vals]


def battery_care(b: dict) -> list[dict]:
    """Battery care flags."""
    flags = []
    events = b.get("events") or []
    if events:
        last = events[-1]
        try:
            d = dt.date.fromisoformat(str(last.get("date"))[:10])
            age = (today() - d).days
        except ValueError:
            age = 0
        if last.get("event") == "charged" and age > 3 and b.get("status") == "active":
            flags.append({"level": "red", "text": f"left fully charged {age} days — storage-charge it"})
    irs = b.get("ir_mohm") or []
    if irs:
        last_cells = [float(c) for c in irs[-1].get("cells", [])]
        if last_cells:
            chem = b.get("chemistry", "lipo")
            if any(ir_flags(last_cells, chem)):
                flags.append({"level": "yellow", "text": "a cell's IR is high or uneven — consider retiring"})
            if len(irs) >= 2:
                first = [float(c) for c in irs[0].get("cells", [])]
                if first and sum(last_cells) / len(last_cells) > 2 * (sum(first) / len(first)):
                    flags.append({"level": "yellow", "text": "IR doubled since first reading"})
    cyc = int(b.get("cycles") or 0)
    if cyc >= 300 and b.get("chemistry", "lipo") in ("lipo", "lihv"):
        flags.append({"level": "yellow", "text": f"{cyc} cycles — retire suggestion"})
    return flags


def copy_vault(src: Path, dst: Path) -> Path:
    """cp -a style copy (used by tests and the smoke script)."""
    shutil.copytree(src, dst, symlinks=True)
    return dst
