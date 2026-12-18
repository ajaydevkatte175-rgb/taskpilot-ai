"""Tools that only read local data: the contact list and a table summariser."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .base import READ, NotFound, Tool, ToolContext, ToolError


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LookupArgs(_Args):
    name: str = Field(min_length=1)


def lookup_contact(args: LookupArgs, ctx: ToolContext) -> dict:
    """Exact match on the full name or the first name, ignoring case. Two people with the
    same first name is an error, not a guess."""
    wanted = args.name.strip().lower()
    contacts = ctx.workspace.contacts
    full = [c for c in contacts if c.name.lower() == wanted]
    matches = full or [c for c in contacts if c.name.split()[0].lower() == wanted]
    if not matches:
        raise NotFound(f"no contact named '{args.name}'")
    if len(matches) > 1:
        names = ", ".join(f"{c.name} <{c.email}>" for c in matches)
        raise ToolError(f"'{args.name}' could be {names}; use the full name or the address")
    return {"name": matches[0].name, "email": matches[0].email}


class SummariseArgs(_Args):
    name: str
    columns: list[str] = Field(min_length=1)
    rows: list[list[Any]]


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return None


def summarise_rows(args: SummariseArgs, ctx: ToolContext) -> dict:
    """Total the last all-numeric column and break it down by the first column."""
    if not args.rows:
        raise ToolError(f"{args.name} has no rows to summarise")
    numeric = [
        i
        for i in range(len(args.columns))
        if all(_number(r[i]) is not None for r in args.rows if i < len(r))
    ]
    if not numeric:
        raise ToolError(f"{args.name} has no numeric column to total")
    value_col = numeric[-1]
    group_col = 0 if value_col != 0 else None
    total = sum(_number(r[value_col]) for r in args.rows)
    lines = [
        f"{args.name}: {len(args.rows)} rows.",
        f"Total {args.columns[value_col]}: {total:,.2f}",
    ]
    if group_col is not None:
        groups: dict[str, float] = {}
        for r in args.rows:
            groups[str(r[group_col])] = groups.get(str(r[group_col]), 0.0) + _number(r[value_col])
        lines.append(f"By {args.columns[group_col]}:")
        lines += [f"- {k}: {v:,.2f}" for k, v in groups.items()]
    return {"text": "\n".join(lines), "total": round(total, 2), "row_count": len(args.rows)}


TOOLS = [
    Tool(
        "contacts.lookup",
        "Look up a contact",
        "Find a person's email address by name.",
        LookupArgs,
        lookup_contact,
        READ,
    ),
    Tool(
        "report.summarise_rows",
        "Summarise a table",
        "Total a table's numeric column, broken down by its first column.",
        SummariseArgs,
        summarise_rows,
        READ,
    ),
]
