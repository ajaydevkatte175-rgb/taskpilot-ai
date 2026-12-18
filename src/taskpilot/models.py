"""Typed data for every stage: what the user asked for, the plan, and what happened."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# ------------------------------------------------------------------- task specs
# The parser turns a goal into exactly one of these. Each field is something the
# planner needs; a goal missing one is rejected before any plan exists.


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SendReport(_Spec):
    """Email a summary of a spreadsheet to people."""

    intent: Literal["send_report"] = "send_report"
    topic: str = Field(min_length=2, description="words to find the spreadsheet by")
    recipients: list[str] = Field(min_length=1, description="names or email addresses")


class ScheduleMeeting(_Spec):
    intent: Literal["schedule_meeting"] = "schedule_meeting"
    attendees: list[str] = Field(min_length=1)
    duration_minutes: int = Field(30, ge=5, le=480)
    when: str = Field(
        "next_week",
        description="today, tomorrow, this_week, next_week, weekday:<name>, "
        "date:<YYYY-MM-DD> or monthday:<month>-<day>",
    )
    topic: str = "Meeting"


class LogEmails(_Spec):
    """Copy matching emails into a tracking spreadsheet, then mark them read."""

    intent: Literal["log_emails"] = "log_emails"
    sender: str = Field(min_length=2)
    sheet: str = Field(min_length=2)
    unread_only: bool = True


class CleanupEmails(_Spec):
    intent: Literal["cleanup_emails"] = "cleanup_emails"
    sender: str = Field(min_length=2, description="required: never delete across the inbox")
    older_than_days: int | None = Field(None, ge=1)


class ShareFile(_Spec):
    intent: Literal["share_file"] = "share_file"
    file: str = Field(min_length=2)
    recipients: list[str] = Field(min_length=1)
    role: Literal["viewer", "commenter", "editor"] = "viewer"


class MeetingFollowup(_Spec):
    """Send a meeting's notes document to the people who attended it."""

    intent: Literal["meeting_followup"] = "meeting_followup"
    meeting: str = Field(min_length=2)


TaskSpec = Annotated[
    SendReport | ScheduleMeeting | LogEmails | CleanupEmails | ShareFile | MeetingFollowup,
    Field(discriminator="intent"),
]

# ------------------------------------------------------------------------ plans

STEP_ID = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
REF = re.compile(r"\$\{([a-z][a-z0-9_]*)((?:\.[A-Za-z0-9_]+)*)\}")


def refs_in(value: Any) -> set[str]:
    """Step ids referenced as ${step.path} anywhere inside an argument value."""
    if isinstance(value, str):
        return {m.group(1) for m in REF.finditer(value)}
    if isinstance(value, list):
        return set().union(*(refs_in(v) for v in value)) if value else set()
    if isinstance(value, dict):
        return set().union(*(refs_in(v) for v in value.values())) if value else set()
    return set()


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    max_attempts: int = Field(3, ge=1, le=10)
    note: str = ""

    @model_validator(mode="after")
    def _check_id(self) -> Step:
        if not STEP_ID.match(self.id):
            raise ValueError(f"step id {self.id!r} must be lowercase letters, digits, _")
        return self


class Plan(BaseModel):
    """A task graph. Validation guarantees it can be run in some order."""

    model_config = ConfigDict(extra="forbid")

    goal: str
    steps: list[Step] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_graph(self) -> Plan:
        ids = [s.id for s in self.steps]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate step ids: {duplicates}")
        known = set(ids)
        for step in self.steps:
            missing = [d for d in step.depends_on if d not in known]
            if missing:
                raise ValueError(f"step {step.id!r} depends on unknown step(s) {missing}")
            if step.id in step.depends_on:
                raise ValueError(f"step {step.id!r} depends on itself")
        self.levels()  # raises on a cycle
        ancestors = self.ancestors()
        for step in self.steps:
            bad = sorted(refs_in(step.args) - ancestors[step.id])
            if bad:
                raise ValueError(
                    f"step {step.id!r} uses output of {bad}, which it does not depend on"
                )
        return self

    def levels(self) -> list[list[str]]:
        """Kahn's algorithm. Each level only needs the levels before it, so the steps in a
        level could run in parallel. Order inside a level follows the plan."""
        remaining = {s.id: set(s.depends_on) for s in self.steps}
        order = [s.id for s in self.steps]
        done: set[str] = set()
        levels = []
        while remaining:
            ready = [i for i in order if i in remaining and remaining[i] <= done]
            if not ready:
                raise ValueError(f"dependency cycle among steps {sorted(remaining)}")
            levels.append(ready)
            done.update(ready)
            for i in ready:
                del remaining[i]
        return levels

    def ancestors(self) -> dict[str, set[str]]:
        by_id = {s.id: s for s in self.steps}
        result: dict[str, set[str]] = {}

        def visit(step_id: str) -> set[str]:
            if step_id not in result:
                deps = set(by_id[step_id].depends_on)
                result[step_id] = deps.union(*(visit(d) for d in deps)) if deps else set()
            return result[step_id]

        for s in self.steps:
            visit(s.id)
        return result

    def step(self, step_id: str) -> Step:
        return next(s for s in self.steps if s.id == step_id)


# ---------------------------------------------------------------------- results

StepStatus = Literal["succeeded", "failed", "skipped", "rejected"]
RunStatus = Literal["succeeded", "failed", "rejected"]


class StepResult(BaseModel):
    step_id: str
    tool: str
    status: StepStatus
    attempts: int = 0
    output: dict[str, Any] | None = None
    error: str | None = None
    approved_by: str | None = None


class RunRecord(BaseModel):
    run_id: str
    goal: str
    spec: dict[str, Any] | None = None
    plan: Plan
    results: list[StepResult] = Field(default_factory=list)
    status: RunStatus = "succeeded"
    started_at: datetime
    finished_at: datetime | None = None

    def result(self, step_id: str) -> StepResult | None:
        return next((r for r in self.results if r.step_id == step_id), None)
