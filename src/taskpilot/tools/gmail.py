"""Mock Gmail: search, draft, send, delete (to trash) and mark read."""

from __future__ import annotations

import re
from datetime import timedelta

from pydantic import BaseModel, ConfigDict, Field

from .base import READ, Annotations, NotFound, Tool, ToolContext, ToolError
from .workspace import Draft, Email, SentMessage

EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$"


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchArgs(_Args):
    sender: str | None = Field(None, description="name, address or domain of the sender")
    text: str | None = Field(None, description="words in the subject")
    unread_only: bool = False
    older_than_days: int | None = Field(None, ge=1)
    min_results: int = Field(0, ge=0, description="fail if fewer messages match")


def search_emails(args: SearchArgs, ctx: ToolContext) -> dict:
    ws = ctx.workspace
    found = []
    for e in sorted(ws.emails, key=lambda e: e.received):
        if e.trashed:
            continue
        if args.sender:
            needle = args.sender.lower()
            if needle not in e.sender.lower() and needle not in e.sender_name.lower():
                continue
        if args.text and args.text.lower() not in e.subject.lower():
            continue
        if args.unread_only and not e.unread:
            continue
        if args.older_than_days and e.received > ws.now - timedelta(days=args.older_than_days):
            continue
        found.append(e)
    if len(found) < args.min_results:
        what = " ".join(
            p
            for p in [
                "unread" if args.unread_only else "",
                "emails",
                f"from '{args.sender}'" if args.sender else "",
                f"about '{args.text}'" if args.text else "",
                f"older than {args.older_than_days} days" if args.older_than_days else "",
            ]
            if p
        )
        raise NotFound(f"no {what}")
    return {
        "count": len(found),
        "ids": [e.id for e in found],
        "messages": [
            {
                "id": e.id,
                "from": e.sender,
                "subject": e.subject,
                "received": e.received.isoformat(),
                "unread": e.unread,
            }
            for e in found
        ],
        # the same messages as rows for a tracking sheet: received date, sender, subject
        "table": [[e.received.date().isoformat(), e.sender, e.subject] for e in found],
    }


class DraftArgs(_Args):
    to: list[str] = Field(min_length=1, description="recipient email addresses")
    subject: str = Field(min_length=1)
    body: str = Field(min_length=1)


def draft_email(args: DraftArgs, ctx: ToolContext) -> dict:
    bad = [a for a in args.to if not re.match(EMAIL_PATTERN, a)]
    if bad:
        raise ToolError(f"not email addresses: {bad}")
    ws = ctx.workspace
    draft = Draft(id=ws.new_id("draft"), to=args.to, subject=args.subject, body=args.body)
    ws.drafts.append(draft)
    return {"draft_id": draft.id, "to": draft.to, "subject": draft.subject}


class SendArgs(_Args):
    draft_id: str


def _draft(ctx: ToolContext, draft_id: str) -> Draft:
    draft = next((d for d in ctx.workspace.drafts if d.id == draft_id), None)
    if draft is None:
        raise NotFound(f"no draft {draft_id}")
    return draft


def preview_send(args: SendArgs, ctx: ToolContext) -> dict:
    draft = _draft(ctx, args.draft_id)
    return {"to": draft.to, "subject": draft.subject, "body": draft.body}


def send_email(args: SendArgs, ctx: ToolContext) -> dict:
    ws = ctx.workspace
    draft = _draft(ctx, args.draft_id)
    if draft.sent_message_id is None:  # sending the same draft twice sends it once
        message = SentMessage(
            id=ws.new_id("msg"),
            draft_id=draft.id,
            to=draft.to,
            subject=draft.subject,
            body=draft.body,
            sent_at=ws.now,
        )
        ws.sent.append(message)
        draft.sent_message_id = message.id
    return {"message_id": draft.sent_message_id, "to": draft.to, "subject": draft.subject}


class IdsArgs(_Args):
    ids: list[str] = Field(min_length=1)


def _emails(ctx: ToolContext, ids: list[str]) -> list[Email]:
    by_id = {e.id: e for e in ctx.workspace.emails}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise NotFound(f"no emails with ids {missing}")
    return [by_id[i] for i in ids]


def preview_delete(args: IdsArgs, ctx: ToolContext) -> dict:
    emails = _emails(ctx, args.ids)
    return {
        "count": len(emails),
        "emails": [f"{e.received:%Y-%m-%d}  {e.sender}  {e.subject}" for e in emails],
    }


def delete_emails(args: IdsArgs, ctx: ToolContext) -> dict:
    by_id = {e.id: e for e in _emails(ctx, args.ids)}
    for i in args.ids:
        by_id[i].trashed = True
    return {"trashed": len(args.ids), "ids": args.ids}


class MarkReadArgs(_Args):
    ids: list[str] = Field(default_factory=list)


def mark_read(args: MarkReadArgs, ctx: ToolContext) -> dict:
    wanted = set(args.ids)
    changed = 0
    for e in ctx.workspace.emails:
        if e.id in wanted and e.unread:
            e.unread = False
            changed += 1
    return {"marked_read": changed}


TOOLS = [
    Tool(
        "gmail.search_emails",
        "Search emails",
        "Find emails by sender, subject words, unread state and age.",
        SearchArgs,
        search_emails,
        READ,
    ),
    Tool(
        "gmail.draft_email",
        "Draft an email",
        "Save an email as a draft. Nothing is sent.",
        DraftArgs,
        draft_email,
        Annotations(read_only=False, destructive=False, idempotent=False, open_world=False),
    ),
    Tool(
        "gmail.send_email",
        "Send a draft",
        "Send a saved draft to its recipients.",
        SendArgs,
        send_email,
        Annotations(read_only=False, destructive=False, idempotent=True, open_world=True),
        preview_send,
    ),
    Tool(
        "gmail.delete_emails",
        "Delete emails",
        "Move emails to the trash.",
        IdsArgs,
        delete_emails,
        Annotations(read_only=False, destructive=True, idempotent=True, open_world=False),
        preview_delete,
    ),
    Tool(
        "gmail.mark_read",
        "Mark emails read",
        "Mark emails as read.",
        MarkReadArgs,
        mark_read,
        Annotations(read_only=False, destructive=False, idempotent=True, open_world=False),
    ),
]
