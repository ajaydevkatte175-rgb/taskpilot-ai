"""Turn a task spec into a plan: a graph of tool calls with their dependencies.

Plans come from fixed templates, one per task type. Later steps use earlier outputs
through references like "${find_sheet.best.id}", which the executor fills in at run time.
Every plan, from here or from a JSON file, is checked against the tool registry before it
runs: known tools, known argument names, required arguments present.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from .models import (
    CleanupEmails,
    LogEmails,
    MeetingFollowup,
    Plan,
    ScheduleMeeting,
    SendReport,
    ShareFile,
    Step,
    TaskSpec,
)
from .tools.base import Registry

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


class PlanningError(ValueError):
    pass


def date_window(when: str, today: date) -> tuple[date, date]:
    """Resolve the parser's `when` into an inclusive date range, relative to today."""
    monday = today - timedelta(days=today.weekday())
    if when == "today":
        return today, today
    if when == "tomorrow":
        return today + timedelta(days=1), today + timedelta(days=1)
    if when == "this_week":
        return today, monday + timedelta(days=4)
    if when == "next_week":
        return monday + timedelta(days=7), monday + timedelta(days=11)
    if when.startswith("weekday:"):
        target = _DAYS.index(when.split(":", 1)[1])
        day = today + timedelta(days=(target - today.weekday()) % 7)
        return day, day
    if when.startswith("date:"):
        day = date.fromisoformat(when.split(":", 1)[1])
        if day < today:
            raise PlanningError(f"{day} is in the past (today is {today})")
        return day, day
    if when.startswith("monthday:"):
        month, day_of_month = (int(x) for x in when.split(":", 1)[1].split("-"))
        try:
            day = date(today.year, month, day_of_month)
            if day < today:
                day = date(today.year + 1, month, day_of_month)
        except ValueError:
            raise PlanningError(f"no such date: month {month}, day {day_of_month}") from None
        return day, day
    raise PlanningError(f"can't read the time {when!r}")


class Planner:
    def __init__(self, now: datetime, owner_name: str = "") -> None:
        self.now = now
        self.signature = owner_name.split()[0] if owner_name else ""

    def plan(self, goal: str, spec: TaskSpec) -> Plan:
        builders = {
            "send_report": self._send_report,
            "schedule_meeting": self._schedule,
            "log_emails": self._log,
            "cleanup_emails": self._cleanup,
            "share_file": self._share,
            "meeting_followup": self._followup,
        }
        return Plan(goal=goal, steps=builders[spec.intent](spec))

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _people(names: list[str]) -> tuple[list[Step], list[str]]:
        """Email addresses pass through; names get a contacts.lookup step each."""
        steps, refs = [], []
        for name in names:
            if EMAIL.match(name):
                refs.append(name)
            else:
                step_id = f"lookup_{len(steps) + 1}"
                steps.append(Step(id=step_id, tool="contacts.lookup", args={"name": name}))
                refs.append(f"${{{step_id}.email}}")
        return steps, refs

    def _sign(self, body: str) -> str:
        return f"{body}\n\n{self.signature}" if self.signature else body

    # ---------------------------------------------------------------- templates

    def _send_report(self, spec: SendReport) -> list[Step]:
        lookups, to = self._people(spec.recipients)
        return [
            *lookups,
            Step(id="find_sheet", tool="drive.search_files",
                 args={"query": spec.topic, "kind": "sheet"}),
            Step(id="read_sheet", tool="sheets.read_rows",
                 args={"file_id": "${find_sheet.best.id}"}, depends_on=["find_sheet"]),
            Step(id="summarise", tool="report.summarise_rows",
                 args={"name": "${read_sheet.name}", "columns": "${read_sheet.columns}",
                       "rows": "${read_sheet.rows}"},
                 depends_on=["read_sheet"]),
            Step(id="draft", tool="gmail.draft_email",
                 args={"to": to, "subject": "Summary: ${read_sheet.name}",
                       "body": self._sign("Hi,\n\nHere is a summary of ${read_sheet.name}."
                                          "\n\n${summarise.text}")},
                 depends_on=["summarise", *[s.id for s in lookups]]),
            Step(id="send", tool="gmail.send_email", args={"draft_id": "${draft.draft_id}"},
                 depends_on=["draft"]),
        ]  # fmt: skip

    def _schedule(self, spec: ScheduleMeeting) -> list[Step]:
        start, end = date_window(spec.when, self.now.date())
        lookups, attendees = self._people(spec.attendees)
        return [
            *lookups,
            Step(id="find_slot", tool="calendar.find_free_slot",
                 args={"duration_minutes": spec.duration_minutes,
                       "start_date": start.isoformat(), "end_date": end.isoformat()}),
            Step(id="create_event", tool="calendar.create_event",
                 args={"title": spec.topic, "start": "${find_slot.start}",
                       "end": "${find_slot.end}", "attendees": attendees},
                 depends_on=["find_slot", *[s.id for s in lookups]]),
        ]  # fmt: skip

    def _log(self, spec: LogEmails) -> list[Step]:
        return [
            Step(id="find_emails", tool="gmail.search_emails",
                 args={"sender": spec.sender, "unread_only": spec.unread_only}),
            Step(id="find_sheet", tool="drive.search_files",
                 args={"query": spec.sheet, "kind": "sheet"}),
            Step(id="append", tool="sheets.append_rows",
                 args={"file_id": "${find_sheet.best.id}", "rows": "${find_emails.table}"},
                 depends_on=["find_emails", "find_sheet"]),
            Step(id="mark_read", tool="gmail.mark_read", args={"ids": "${find_emails.ids}"},
                 depends_on=["append"],
                 note="only after the rows are saved, so a failed append can be rerun"),
        ]  # fmt: skip

    def _cleanup(self, spec: CleanupEmails) -> list[Step]:
        search = {"sender": spec.sender, "min_results": 1}
        if spec.older_than_days:
            search["older_than_days"] = spec.older_than_days
        return [
            Step(id="find_emails", tool="gmail.search_emails", args=search),
            Step(id="delete", tool="gmail.delete_emails", args={"ids": "${find_emails.ids}"},
                 depends_on=["find_emails"]),
        ]  # fmt: skip

    def _share(self, spec: ShareFile) -> list[Step]:
        lookups, emails = self._people(spec.recipients)
        return [
            *lookups,
            Step(id="find_file", tool="drive.search_files", args={"query": spec.file}),
            Step(id="share", tool="drive.share_file",
                 args={"file_id": "${find_file.best.id}", "emails": emails, "role": spec.role},
                 depends_on=["find_file", *[s.id for s in lookups]]),
        ]  # fmt: skip

    def _followup(self, spec: MeetingFollowup) -> list[Step]:
        return [
            Step(id="find_meeting", tool="calendar.search_events",
                 args={"query": spec.meeting, "past_only": True}),
            Step(id="find_notes", tool="drive.search_files",
                 args={"query": f"{spec.meeting} notes", "kind": "doc"}),
            Step(id="read_notes", tool="drive.read_doc", args={"file_id": "${find_notes.best.id}"},
                 depends_on=["find_notes"]),
            Step(id="draft", tool="gmail.draft_email",
                 args={"to": "${find_meeting.best.attendees}",
                       "subject": "Notes: ${find_meeting.best.title}",
                       "body": self._sign("Hi all,\n\nNotes from ${find_meeting.best.title}:"
                                          "\n\n${read_notes.content}")},
                 depends_on=["find_meeting", "read_notes"]),
            Step(id="send", tool="gmail.send_email", args={"draft_id": "${draft.draft_id}"},
                 depends_on=["draft"]),
        ]  # fmt: skip


def check_against_tools(plan: Plan, registry: Registry) -> list[str]:
    """Problems that would stop the plan: unknown tools, unknown or missing arguments.
    Values that are references can only be checked once they are filled in."""
    problems = []
    for step in plan.steps:
        if step.tool not in registry:
            problems.append(f"{step.id}: unknown tool {step.tool!r}")
            continue
        fields = registry.get(step.tool).input_model.model_fields
        unknown = sorted(set(step.args) - set(fields))
        if unknown:
            problems.append(f"{step.id}: {step.tool} has no argument(s) {unknown}")
        required = [n for n, f in fields.items() if f.is_required() and n not in step.args]
        if required:
            problems.append(f"{step.id}: {step.tool} needs {required}")
    return problems
