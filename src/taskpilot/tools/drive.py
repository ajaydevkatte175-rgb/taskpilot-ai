"""Mock Drive and Sheets: find files, read them, share them, append rows."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .base import READ, Annotations, NotFound, Tool, ToolContext, ToolError
from .gmail import EMAIL_PATTERN
from .workspace import File

_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "an", "of", "for", "and", "file", "doc", "document", "sheet", "my", "our"}


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def _brief(f: File) -> dict[str, Any]:
    return {"id": f.id, "name": f.name, "kind": f.kind, "modified": f.modified.isoformat()}


class SearchFilesArgs(_Args):
    query: str = Field(min_length=1)
    kind: Literal["doc", "sheet"] | None = None


def search_files(args: SearchFilesArgs, ctx: ToolContext) -> dict:
    """Rank files by how many query words their name contains; newest wins a tie.
    Every query word has to appear, so 'Q1 sales' doesn't quietly match 'Q3 Sales'."""
    wanted = _words(args.query)
    if not wanted:
        raise ToolError(f"query {args.query!r} has no searchable words")
    matches = []
    for f in ctx.workspace.files:
        if args.kind and f.kind != args.kind:
            continue
        name_words = _words(f.name)
        # allow singular/plural: "notes" finds "Note", "invoice" finds "Invoices"
        name_words |= {w.rstrip("s") for w in name_words}
        if all(w in name_words or w.rstrip("s") in name_words for w in wanted):
            matches.append(f)
    if not matches:
        raise NotFound(f"no {args.kind or 'file'} named like '{args.query}'")
    matches.sort(key=lambda f: f.modified, reverse=True)
    return {
        "count": len(matches),
        "best": _brief(matches[0]),
        "files": [_brief(f) for f in matches],
    }


class FileArgs(_Args):
    file_id: str


def _get(ctx: ToolContext, file_id: str, kind: str) -> File:
    f = ctx.workspace.file(file_id)
    if f is None:
        raise NotFound(f"no file {file_id}")
    if f.kind != kind:
        raise ToolError(f"{f.name} is a {f.kind}, not a {kind}")
    return f


def read_doc(args: FileArgs, ctx: ToolContext) -> dict:
    f = _get(ctx, args.file_id, "doc")
    return {"id": f.id, "name": f.name, "content": f.content}


class ShareArgs(_Args):
    file_id: str
    emails: list[str] = Field(min_length=1)
    role: Literal["viewer", "commenter", "editor"] = "viewer"


def preview_share(args: ShareArgs, ctx: ToolContext) -> dict:
    f = ctx.workspace.file(args.file_id)
    if f is None:
        raise NotFound(f"no file {args.file_id}")
    return {"file": f.name, "share with": args.emails, "role": args.role,
            "already shared with": sorted(f.shared_with)}  # fmt: skip


def share_file(args: ShareArgs, ctx: ToolContext) -> dict:
    bad = [a for a in args.emails if not re.match(EMAIL_PATTERN, a)]
    if bad:
        raise ToolError(f"not email addresses: {bad}")
    f = ctx.workspace.file(args.file_id)
    if f is None:
        raise NotFound(f"no file {args.file_id}")
    for address in args.emails:
        f.shared_with[address] = args.role
    return {"file_id": f.id, "name": f.name, "shared_with": dict(f.shared_with)}


def read_rows(args: FileArgs, ctx: ToolContext) -> dict:
    f = _get(ctx, args.file_id, "sheet")
    return {"id": f.id, "name": f.name, "columns": f.columns, "rows": f.rows}


class AppendArgs(_Args):
    file_id: str
    rows: list[list[str | int | float]]


def append_rows(args: AppendArgs, ctx: ToolContext) -> dict:
    f = _get(ctx, args.file_id, "sheet")
    wrong = [r for r in args.rows if len(r) != len(f.columns)]
    if wrong:
        raise ToolError(f"{f.name} has {len(f.columns)} columns; got rows of other widths")
    f.rows.extend(args.rows)
    f.modified = ctx.workspace.now
    return {"name": f.name, "appended": len(args.rows), "row_count": len(f.rows)}


TOOLS = [
    Tool(
        "drive.search_files",
        "Find files",
        "Find docs or sheets whose name contains every word of the query.",
        SearchFilesArgs,
        search_files,
        READ,
    ),
    Tool("drive.read_doc", "Read a doc", "Read the text of a doc.", FileArgs, read_doc, READ),
    Tool(
        "drive.share_file",
        "Share a file",
        "Give people access to a file as viewer, commenter or editor.",
        ShareArgs,
        share_file,
        Annotations(read_only=False, destructive=False, idempotent=True, open_world=True),
        preview_share,
    ),
    Tool(
        "sheets.read_rows",
        "Read a sheet",
        "Read the columns and rows of a sheet.",
        FileArgs,
        read_rows,
        READ,
    ),
    Tool(
        "sheets.append_rows",
        "Append rows",
        "Add rows to the end of a sheet.",
        AppendArgs,
        append_rows,
        Annotations(read_only=False, destructive=False, idempotent=False, open_world=False),
    ),
]
