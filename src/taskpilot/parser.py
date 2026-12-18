"""Turn a plain-English goal into a typed task spec, with rules and no model.

Each task type has a trigger (words that must appear) and slot patterns. A goal that
matches no trigger, or matches one but is missing something the plan needs, raises
`ParseError` saying what is missing. The output is a Pydantic model, so an LLM-based
parser could replace this one later as long as it produced the same models.
"""

from __future__ import annotations

import re

from pydantic import TypeAdapter, ValidationError

from .models import (
    CleanupEmails,
    LogEmails,
    MeetingFollowup,
    ScheduleMeeting,
    SendReport,
    ShareFile,
    TaskSpec,
)

EXAMPLES = [
    "Email the Q3 sales summary to Priya",
    "Schedule a 30 minute meeting with Rahul and sara@harborline.example next week "
    "about the brand refresh",
    "Log unread emails from PrintHub in the vendor invoice tracker",
    "Delete Design Weekly newsletters older than 30 days",
    "Share the onboarding guide with sara@harborline.example as a viewer",
    "Send the notes from the budget review meeting to everyone who attended",
]

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "six": 6}
_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_GENERIC_MEETING = {"meeting", "call", "sync", "the meeting", "last meeting"}
_POLITE = re.compile(r"^(?:(?:can|could|would|will) you\s+|please\s+|kindly\s+)+", re.I)
_FILLER = {"the", "my", "our", "all", "a", "an", "old", "any", "every", "some"}
_spec = TypeAdapter(TaskSpec)


class ParseError(ValueError):
    """The goal can't be turned into a task spec; the message says why."""


def _clean(text: str) -> str:
    words = text.strip(" ,.;:!?\"'").split()
    while words and words[0].lower() in _FILLER:
        words.pop(0)
    return " ".join(words)


def split_people(text: str) -> list[str]:
    """'Rahul, Priya and sara@x.example' -> ['Rahul', 'Priya', 'sara@x.example']."""
    parts = re.split(r"\s*(?:,|\band\b|&)\s*", text)
    return [p for p in (_clean(x) for x in parts) if p]


_PEOPLE_END = (
    r"(?=\s+(?:about|regarding|re|to discuss|on|for|next|this|tomorrow|today|as|at|in|by"
    r"|so|who|and let)\b|[.?!](?=\s|$)|$)"
)


def _people_after(word: str, text: str) -> list[str]:
    m = re.search(rf"\b{word}\s+(.+?){_PEOPLE_END}", text, re.IGNORECASE)
    return split_people(m.group(1)) if m else []


def parse_duration(text: str) -> int | None:
    if m := re.search(r"(\d+)\s*-?\s*(?:minutes?|mins?)\b", text):
        return int(m.group(1))
    if m := re.search(r"(\d+(?:\.\d+)?)\s*-?\s*(?:hours?|hrs?|h)\b", text):
        return round(float(m.group(1)) * 60)
    if re.search(r"\bhalf(?: an|-an)?[ -]hour\b", text):
        return 30
    if re.search(r"\b(?:an|one)[ -]hour\b", text):
        return 60
    return None


def parse_when(text: str) -> str | None:
    if m := re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text):
        return f"date:{m.group(1)}"
    if m := re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({'|'.join(_MONTHS)})[a-z]*\b", text):
        return f"monthday:{_MONTHS.index(m.group(2)) + 1}-{int(m.group(1))}"
    for phrase in ("today", "tomorrow", "this week", "next week"):
        if re.search(rf"\b{phrase}\b", text):
            return phrase.replace(" ", "_")
    if m := re.search(rf"\b(?:on\s+|this\s+|next\s+)?({'|'.join(_DAYS)})\b", text):
        return f"weekday:{m.group(1)}"
    return None


def parse_age_days(text: str) -> int | None:
    m = re.search(r"older than (\d+|an?|one|two|three|four|six)\s+(day|week|month)s?", text)
    if not m:
        return None
    count = int(m.group(1)) if m.group(1).isdigit() else _NUMBERS[m.group(1)]
    return count * {"day": 1, "week": 7, "month": 30}[m.group(2)]


# ------------------------------------------------------------------- per intent


def _followup(goal: str, low: str) -> MeetingFollowup:
    patterns = [
        r"\bnotes (?:from|of|for) (?:the |our |my |today's |yesterday's )?(.+?)"
        r"(?: meeting| call| sync)?(?= to\b|[.?!](?=\s|$)|$)",
        r"\b(?:from|of|at|in|after|on) (?:the |our |my |today's |yesterday's )?(.+?) "
        r"(?:meeting|call|sync)\b",
        r"\b(?:send|email|share|forward) (?:the |our )?(.+?) notes\b",
    ]
    for pattern in patterns:
        if m := re.search(pattern, low):
            name = _clean(m.group(1))
            if len(name) >= 2 and name not in _GENERIC_MEETING:
                return MeetingFollowup(meeting=name)
    raise ParseError("Which meeting? Say e.g. 'the notes from the budget review meeting'.")


def _cleanup(goal: str, low: str) -> CleanupEmails:
    sender = None
    if m := re.search(
        r"\bfrom\s+(.+?)(?=\s+(?:that|which|older|received|before)\b|[.?!](?=\s|$)|$)",
        goal,
        re.IGNORECASE,
    ):
        sender = _clean(m.group(1))
    elif m := re.search(
        r"\b(?:delete|remove|trash|clean up|clear out|get rid of)\s+(.+?)\s+"
        r"(?:newsletters?|e-?mails?|messages?|mails?)\b",
        goal,
        re.IGNORECASE,
    ):
        sender = _clean(m.group(1)) or None
    if not sender or sender.lower() in {"unread", "read", "inbox"}:
        raise ParseError(
            "Delete emails from whom? I only delete emails from a named sender, "
            "never across the whole inbox."
        )
    return CleanupEmails(sender=sender, older_than_days=parse_age_days(low))


def _log(goal: str, low: str) -> LogEmails:
    sheet = None
    if m := re.search(
        r"\b(?:in|into|to|on)\s+(?:the\s+|my\s+|our\s+)?"
        r"([\w ]+?\b(?:sheet|tracker|spreadsheet|log))\b",
        goal,
        re.IGNORECASE,
    ):
        sheet = _clean(m.group(1))
    sender = None
    if m := re.search(
        r"\bfrom\s+(.+?)(?=\s+(?:in|into|to|on)\b|[.?!](?=\s|$)|$)", goal, re.IGNORECASE
    ):
        sender = _clean(m.group(1))
    missing = [n for n, v in (("sender", sender), ("sheet", sheet)) if not v]
    if missing:
        raise ParseError(
            f"Missing {' and '.join(missing)}: say whose emails and which sheet, e.g. "
            "'Log unread emails from PrintHub in the vendor invoice tracker'."
        )
    unread = not re.search(r"\ball\b", low) or "unread" in low
    return LogEmails(sender=sender, sheet=sheet, unread_only=unread)


def _schedule(goal: str, low: str) -> ScheduleMeeting:
    attendees = _people_after("with", goal)
    if not attendees:
        raise ParseError("Who should be invited? Say 'with <name or email>'.")
    topic = "Meeting"
    if m := re.search(
        r"\b(?:about|regarding|re:?|to discuss)\s+(?:the\s+|our\s+)?(.+?)"
        r"(?=\s+(?:next|this|tomorrow|today|on|with|for)\b|[.?!](?=\s|$)|$)",
        goal,
        re.IGNORECASE,
    ):
        topic = _clean(m.group(1))
        topic = topic[:1].upper() + topic[1:]
    spec = {"attendees": attendees, "topic": topic}
    if (minutes := parse_duration(low)) is not None:
        spec["duration_minutes"] = minutes
    if (when := parse_when(low)) is not None:
        spec["when"] = when
    return ScheduleMeeting(**spec)


def _share(goal: str, low: str) -> ShareFile:
    m = re.search(r"\bshare\s+(.+?)\s+with\b", goal, re.IGNORECASE)
    recipients = _people_after("with", goal)
    if not m or not recipients:
        raise ParseError("Share what with whom? Say 'share <file> with <name or email>'.")
    role = "viewer"
    if re.search(r"\b(?:editor|edit access|can edit|edit rights)\b", low):
        role = "editor"
    elif re.search(r"\bcomment", low):
        role = "commenter"
    return ShareFile(file=_clean(m.group(1)), recipients=recipients, role=role)


_REPORT = r"(?:summary|report|numbers|figures|totals)"


def _report(goal: str, low: str) -> SendReport:
    topic = None
    recipients: list[str] = []
    # "send Priya and Rahul a summary of the Q4 sales sheet"
    if m := re.search(
        rf"\b(?:send|email|mail)\s+(.+?)\s+(?:a|the)\s+{_REPORT}\s+(?:of|for|on)\s+"
        r"(?:the\s+)?(.+?)(?:\s+(?:sheet|spreadsheet))?(?=[.?!]|$)",
        goal,
        re.IGNORECASE,
    ):
        recipients, topic = split_people(m.group(1)), _clean(m.group(2))
    else:
        # "email the Q3 sales summary to Priya" / "send a summary of Q3 sales to Priya"
        if m := re.search(
            rf"\b(?:the\s+|our\s+|a\s+)?([\w ]+?)\s+{_REPORT}\b", goal, re.IGNORECASE
        ):
            topic = _clean(re.sub(r"^(?:email|send|mail|forward)\s+", "", m.group(1), flags=re.I))
        if not topic and (
            m := re.search(
                rf"\b{_REPORT}\s+(?:of|for|on)\s+(.+?)(?=\s+to\b|[.?!](?=\s|$)|$)",
                goal,
                re.IGNORECASE,
            )
        ):
            topic = _clean(m.group(1))
        recipients = _people_after("to", goal)
    missing = [n for n, v in (("what to summarise", topic), ("recipients", recipients)) if not v]
    if missing:
        raise ParseError(
            f"Missing {' and '.join(missing)}: e.g. 'Email the Q3 sales summary to Priya'."
        )
    return SendReport(topic=topic, recipients=recipients)


# ----------------------------------------------------------------------- parse


def parse(goal: str) -> TaskSpec:
    text = _POLITE.sub("", " ".join(goal.split()))
    low = text.lower()
    if not low:
        raise ParseError("The goal is empty.")
    try:
        if re.search(r"\b(?:notes|minutes)\b", low) and re.search(
            r"\b(?:everyone|attendees|attended|people|participants|whole team|follow[- ]?up)\b",
            low,
        ):
            return _followup(text, low)
        if re.search(r"\b(?:delete|remove|trash|clean up|clear out|get rid of)\b", low) and (
            re.search(r"\b(?:e-?mails?|newsletters?|messages?|mails?)\b", low)
        ):
            return _cleanup(text, low)
        if (
            re.search(r"\b(?:log|record|track|add|copy|put)\b", low)
            and re.search(r"\b(?:e-?mails?|messages?|invoices?)\b", low)
            and re.search(r"\b(?:sheet|tracker|spreadsheet)\b", low)
        ):
            return _log(text, low)
        if re.search(r"\b(?:schedule|set up|book|arrange|organi[sz]e|plan)\b", low) and (
            re.search(r"\b(?:meeting|call|sync|catch-?up|chat|1:1|one-on-one)\b", low)
        ):
            return _schedule(text, low)
        if re.search(r"\bshare\b", low):
            return _share(text, low)
        if re.search(r"\b(?:email|send|mail|forward)\b", low) and re.search(rf"\b{_REPORT}\b", low):
            return _report(text, low)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ParseError(f"Understood the request but a value is invalid: {problems}") from None
    raise ParseError(
        "I can't plan this. I can: email a summary of a sheet, schedule a meeting, log "
        "emails in a sheet, delete a sender's emails, share a file, or send meeting notes. "
        "For example: " + "; ".join(f"'{e}'" for e in EXAMPLES[:3]) + "."
    )


def spec_from_dict(data: dict) -> TaskSpec:
    """Validate a spec written elsewhere (a file, another parser) into the same models."""
    return _spec.validate_python(data)
