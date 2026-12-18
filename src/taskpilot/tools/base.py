"""What a tool is: a typed input model, a handler, and MCP-style annotations.

The definitions follow the MCP tool shape (name, title, description, inputSchema,
annotations) so the same tools could be served over MCP later. The annotations are hints
about behaviour, and they drive one rule here: a tool that changes something and is either
destructive or reaches people outside the workspace needs a person's approval.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from .workspace import Workspace


class ToolError(Exception):
    """The call can't succeed as asked (bad input, nothing found). Not retried."""


class NotFound(ToolError):
    pass


class TransientToolError(ToolError):
    """A temporary failure (timeout, rate limit). Safe to retry."""


@dataclass(frozen=True)
class Annotations:
    """MCP tool annotations. MCP's defaults are readOnly=false, destructive=true,
    idempotent=false, openWorld=true; every tool here sets all four explicitly."""

    read_only: bool
    destructive: bool
    idempotent: bool
    open_world: bool

    def to_mcp(self) -> dict[str, bool]:
        return {
            "readOnlyHint": self.read_only,
            "destructiveHint": self.destructive,
            "idempotentHint": self.idempotent,
            "openWorldHint": self.open_world,
        }


READ = Annotations(read_only=True, destructive=False, idempotent=True, open_world=False)


@dataclass
class ToolContext:
    workspace: Workspace
    idempotency_key: str | None = None


Handler = Callable[[Any, ToolContext], dict[str, Any]]
Preview = Callable[[Any, ToolContext], dict[str, Any]]


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    input_model: type[BaseModel]
    handler: Handler
    annotations: Annotations
    preview: Preview | None = None  # what a person approving the call needs to see

    @property
    def needs_approval(self) -> bool:
        a = self.annotations
        return not a.read_only and (a.destructive or a.open_world)

    def schema(self) -> dict[str, Any]:
        """The tool as an MCP tool definition (name and inputSchema are required there)."""
        input_schema = self.input_model.model_json_schema()
        input_schema.pop("title", None)
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": input_schema,
            "annotations": {"title": self.title, **self.annotations.to_mcp()},
        }

    def parse_args(self, args: dict[str, Any]) -> BaseModel:
        try:
            return self.input_model.model_validate(args)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'args'}: {e['msg']}" for e in exc.errors()
            )
            raise ToolError(f"invalid arguments for {self.name}: {problems}") from None

    def describe(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        """The effect of a call in readable terms, for the approval prompt: the email
        that will go out rather than a draft id. Reads state, changes nothing."""
        parsed = self.parse_args(args)
        return self.preview(parsed, ctx) if self.preview else parsed.model_dump(mode="json")

    def call(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        """Run the tool. A repeated idempotency key returns the first result without
        running the handler again; the mock services keep those keys in their state,
        the way a real API keeps them server-side."""
        parsed = self.parse_args(args)
        key = ctx.idempotency_key if not self.annotations.read_only else None
        if key is not None:
            stored = ctx.workspace.idempotency.get(_key(self.name, key))
            if stored is not None:
                return stored
        output = self.handler(parsed, ctx)
        if key is not None:
            ctx.workspace.idempotency[_key(self.name, key)] = output
        return output


def _key(tool: str, key: str) -> str:
    return hashlib.sha256(f"{tool}|{key}".encode()).hexdigest()[:24]


class Registry:
    def __init__(self, tools: list[Tool]) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"duplicate tool name {tool.name}")
            self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError:
            raise ToolError(f"unknown tool {name!r}") from None

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __iter__(self):
        return iter(self._tools.values())

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self]

    def schemas_json(self) -> str:
        return json.dumps(self.schemas(), indent=2)
