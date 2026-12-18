"""Mock Calendar: find a free slot, create an event (sends invites), search past events."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .base import READ, Annotations, NotFound, Tool, ToolContext
from .workspace import Event

SLOT_STEP = timedelta(minutes=30)


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FreeSlotArgs(_Args):
    duration_minutes: int = Field(ge=5, le=480)
    start_date: date
    end_date: date = Field(description="inclusive")


def find_free_slot(args: FreeSlotArgs, ctx: ToolContext) -> dict:
    """The earliest weekday slot in working hours, after `now`, that doesn't overlap any
    event on this calendar. Only the owner's calendar exists in the mock, so the attendees'
    own calendars are not checked."""
    ws = ctx.workspace
    busy = [(e.start, e.end) for e in ws.events]
    length = timedelta(minutes=args.duration_minutes)
    open_hour, close_hour = ws.working_hours
    day = args.start_date
    while day <= args.end_date:
        if day.weekday() < 5:
            slot = datetime.combine(day, datetime.min.time()) + timedelta(hours=open_hour)
            close = datetime.combine(day, datetime.min.time()) + timedelta(hours=close_hour)
            while slot + length <= close:
                end = slot + length
                if slot >= ws.now and not any(s < end and slot < e for s, e in busy):
                    return {"start": slot.isoformat(), "end": end.isoformat()}
                slot += SLOT_STEP
        day += timedelta(days=1)
    raise NotFound(
        f"no free {args.duration_minutes}-minute slot between {args.start_date} and {args.end_date}"
    )


class CreateEventArgs(_Args):
    title: str = Field(min_length=1)
    start: datetime
    end: datetime
    attendees: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _order(self) -> CreateEventArgs:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


def create_event(args: CreateEventArgs, ctx: ToolContext) -> dict:
    ws = ctx.workspace
    event = Event(
        id=ws.new_id("event"),
        title=args.title,
        start=args.start,
        end=args.end,
        attendees=args.attendees,
    )
    ws.events.append(event)
    return {
        "event_id": event.id,
        "title": event.title,
        "start": event.start.isoformat(),
        "end": event.end.isoformat(),
        "invited": event.attendees,
    }


class SearchEventsArgs(_Args):
    query: str = Field(min_length=1)
    past_only: bool = True


def search_events(args: SearchEventsArgs, ctx: ToolContext) -> dict:
    """Events whose title contains the query; the most recent one is `best`."""
    ws = ctx.workspace
    needle = args.query.lower()
    found = [
        e
        for e in ws.events
        if needle in e.title.lower() and (not args.past_only or e.end <= ws.now)
    ]
    if not found:
        when = "past " if args.past_only else ""
        raise NotFound(f"no {when}event named like '{args.query}'")
    found.sort(key=lambda e: e.start, reverse=True)

    def brief(e):
        return {
            "id": e.id,
            "title": e.title,
            "start": e.start.isoformat(),
            "attendees": e.attendees,
        }

    return {"count": len(found), "best": brief(found[0]), "events": [brief(e) for e in found]}


TOOLS = [
    Tool(
        "calendar.find_free_slot",
        "Find a free slot",
        "Find the earliest time in working hours with nothing on the calendar.",
        FreeSlotArgs,
        find_free_slot,
        READ,
    ),
    Tool(
        "calendar.create_event",
        "Create an event",
        "Add an event to the calendar and send invitations to the attendees.",
        CreateEventArgs,
        create_event,
        Annotations(read_only=False, destructive=False, idempotent=False, open_world=True),
    ),
    Tool(
        "calendar.search_events",
        "Search events",
        "Find calendar events by title.",
        SearchEventsArgs,
        search_events,
        READ,
    ),
]
