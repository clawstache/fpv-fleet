"""Version 1 PIDtuna session interchange (JSON only, never flight logs)."""
import re
from typing import Annotated, Literal
from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from .vault import BadInput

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
