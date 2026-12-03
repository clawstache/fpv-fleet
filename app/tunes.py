"""Version 1 PIDtuna session interchange (JSON only, never flight logs)."""
import json
import re
from typing import Annotated, Literal
from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from .vault import BadInput, NotFound

Stage = Annotated[int, Field(ge=0, lt=8)]
Short = Annotated[str, Field(max_length=100)]


class Model(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')


class Reference(Model):
    filename: Annotated[str, Field(min_length=1, max_length=255)]
    logIndex: Annotated[int, Field(ge=0)]


class TestRecord(Model):
    id: Annotated[str, Field(min_length=1, max_length=100)]
    created: Annotated[str, Field(max_length=40)]
    stage: Stage
    setting: Annotated[str, Field(min_length=1, max_length=120)]
    before: Annotated[str, Field(max_length=80)]
    after: Annotated[str, Field(max_length=80)]
    observation: Annotated[str, Field(max_length=1200)]
    heat: Literal['Normal', 'Warm', 'Hot', 'Not checked']
    outcome: Literal['Keep', 'Revert', 'Retest']
    log: Reference | None = None

    @field_validator('created')
    @classmethod
    def timestamp(cls, value):
        # Match guidedSession.ts: four-digit UTC timestamp, optional milliseconds.
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{3})?Z', value):
            raise ValueError('expected UTC timestamp (YYYY-MM-DDTHH:mm:ss[.sss]Z)')
        # strptime, not fromisoformat: newer Pythons accept hour 24 there, the session format does not.
        datetime.strptime(value[:19], '%Y-%m-%dT%H:%M:%S')
        return value


class Session(Model):
    version: Literal[1]
    name: Short
    stage: Stage
    checks: Annotated[list[Annotated[list[bool], Field(min_length=3, max_length=3)]], Field(min_length=8, max_length=8)]
    notes: Annotated[list[Annotated[str, Field(max_length=5000)]], Field(min_length=8, max_length=8)]
    tests: Annotated[list[TestRecord], Field(max_length=100)]


def parse_session(raw):
    try:
        session = Session.model_validate_json(bytes(raw))
    except ValidationError as exc:
        error = exc.errors()[0]
        field = '.'.join(map(str, error['loc'])) or 'session'
        raise BadInput(f"Invalid version 1 guided session at {field}: {error['msg']}") from exc
    if len(set(t.id for t in session.tests)) != len(session.tests):
        raise BadInput('Duplicate test id')
    return session.model_dump(exclude_none=True)


# ---- reading saved sessions (tunes/<drone>/<stamp>.json) for the built-in pages --------------------

SESSION_FILE_RE = re.compile(r"[0-9]{8}T[0-9]{12}Z\.json")


def _session_file(vault, key: str, name: str):
    """Path of one saved session. Drone first, then the exact file-name pattern, then a real file
    (not a link) that sits directly in tunes/<drone>/."""
    base = vault._drone_dir("tunes", key)
    if not SESSION_FILE_RE.fullmatch(name or ""):
        raise NotFound("saved session not found")
    p = base / name
    if p.is_symlink() or not p.is_file() or p.resolve().parent != base:
        raise NotFound("saved session not found")
    return p


def _saved_at(name: str) -> datetime | None:
    try:
        return datetime.strptime(name, "%Y%m%dT%H%M%S%fZ.json")
    except ValueError:
        return None


def load_session(vault, key: str, name: str) -> dict:
    """One saved session as stored. A file that is not a JSON object is reported, not rendered."""
    p = _session_file(vault, key, name)
    try:
        data = json.loads(p.read_text())
    except (ValueError, UnicodeDecodeError) as e:
        raise BadInput(f"{name} is not valid JSON") from e
    if not isinstance(data, dict):
        raise BadInput(f"{name} is not a saved session")
    return data


def saved_sessions(vault, key: str) -> list[dict]:
    """Saved sessions of a drone, newest first: file name, time saved and a few fields for the list."""
    base = vault._drone_dir("tunes", key)
    out = []
    if not base.is_dir():
        return out
    for p in sorted(base.iterdir(), reverse=True):
        if not SESSION_FILE_RE.fullmatch(p.name) or p.is_symlink() or not p.is_file():
            continue
        row = {"file": p.name, "saved": _saved_at(p.name), "name": "", "stage": None, "tests": None}
        try:
            data = json.loads(p.read_text())
        except (ValueError, UnicodeDecodeError):
            data = None
        if isinstance(data, dict):
            tests = data.get("tests")
            row.update(name=str(data.get("name") or ""), stage=data.get("stage"),
                       tests=len(tests) if isinstance(tests, list) else None)
        out.append(row)
    return out
