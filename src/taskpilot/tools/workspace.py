"""The mock workspace: one JSON file standing in for a mailbox, a drive and a calendar.

Times are local and naive (no time zone), and the workspace has its own clock (`now`), so
"next week" means the same thing every time the demo or the tests run.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Contact(_Model):
    name: str
    email: str


class Email(_Model):
    id: str
    sender: str = Field(alias="from")
    sender_name: str = ""
    to: list[str]
    subject: str
    body: str = ""
    received: datetime
    unread: bool = False
    trashed: bool = False


class Draft(_Model):
    id: str
    to: list[str]
    subject: str
    body: str
    sent_message_id: str | None = None


class SentMessage(_Model):
    id: str
    draft_id: str
    to: list[str]
    subject: str
    body: str
    sent_at: datetime


class File(_Model):
    id: str
    name: str
    kind: Literal["doc", "sheet"]
    modified: datetime
    content: str = ""
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    shared_with: dict[str, str] = Field(default_factory=dict)


class Event(_Model):
    id: str
    title: str
    start: datetime
    end: datetime
    attendees: list[str] = Field(default_factory=list)


class Workspace(_Model):
    now: datetime
    owner: Contact
    working_hours: tuple[int, int] = (9, 18)
    contacts: list[Contact] = Field(default_factory=list)
    emails: list[Email] = Field(default_factory=list)
    drafts: list[Draft] = Field(default_factory=list)
    sent: list[SentMessage] = Field(default_factory=list)
    files: list[File] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    # idempotency key -> first result; kept "server-side" like a real API would
    idempotency: dict[str, dict[str, Any]] = Field(default_factory=dict)
    counters: dict[str, int] = Field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> Workspace:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(self.model_dump_json(by_alias=True, indent=2), encoding="utf-8")
        tmp.replace(path)

    def new_id(self, prefix: str) -> str:
        self.counters[prefix] = self.counters.get(prefix, 0) + 1
        return f"{prefix}-{self.counters[prefix]}"

    def file(self, file_id: str) -> File | None:
        return next((f for f in self.files if f.id == file_id), None)
