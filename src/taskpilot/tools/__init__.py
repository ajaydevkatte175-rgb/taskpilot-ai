"""The tool registry: mock Gmail, Drive, Sheets, Calendar, contacts and a summariser."""

from . import calendar, drive, gmail, local
from .base import (
    Annotations,
    NotFound,
    Registry,
    Tool,
    ToolContext,
    ToolError,
    TransientToolError,
)
from .workspace import Workspace

__all__ = [
    "Annotations",
    "NotFound",
    "Registry",
    "Tool",
    "ToolContext",
    "ToolError",
    "TransientToolError",
    "Workspace",
    "default_registry",
]


def default_registry() -> Registry:
    return Registry([*gmail.TOOLS, *drive.TOOLS, *calendar.TOOLS, *local.TOOLS])
