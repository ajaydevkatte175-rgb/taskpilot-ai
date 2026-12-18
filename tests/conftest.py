import pytest

from taskpilot.store import fixture_text
from taskpilot.tools import ToolContext, Workspace, default_registry


@pytest.fixture
def ws() -> Workspace:
    return Workspace.model_validate_json(fixture_text())


@pytest.fixture(scope="session")
def registry():
    return default_registry()


@pytest.fixture
def call(ws, registry):
    """Call a tool by name against the fresh workspace."""

    def _call(tool, key=None, /, **args):
        return registry.get(tool).call(args, ToolContext(ws, idempotency_key=key))

    return _call
