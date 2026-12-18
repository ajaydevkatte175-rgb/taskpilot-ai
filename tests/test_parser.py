from pathlib import Path

import pytest

from taskpilot.evalset import load, score
from taskpilot.parser import (
    EXAMPLES,
    ParseError,
    parse,
    parse_age_days,
    parse_duration,
    parse_when,
    split_people,
)

GOALS = load(Path(__file__).resolve().parents[1] / "data" / "eval_goals.jsonl")

# Phrasings the rules don't cover. Kept visible here and in the README instead of being
# patched one by one; a change that fixes one has to update this list.
KNOWN_MISSES = {
    "Put a call with Sara in the calendar for Thursday",
    "Record Sara's emails in the client feedback sheet",
    "Give Rahul edit access to the budget review notes",
}


@pytest.mark.parametrize("outcome", score(GOALS), ids=lambda o: o.goal[:50])
def test_labelled_goals(outcome):
    if outcome.goal in KNOWN_MISSES:
        assert not outcome.correct, "a known miss now passes: update KNOWN_MISSES"
    else:
        assert outcome.correct, outcome.got


def test_every_example_parses():
    for goal in EXAMPLES:
        parse(goal)


@pytest.mark.parametrize(
    ("text", "minutes"),
    [("30 minute call", 30), ("a 45-min sync", 45), ("1 hour", 60), ("1.5 hours", 90),
     ("half an hour", 30), ("an hour", 60), ("a meeting", None)],
)  # fmt: skip
def test_duration(text, minutes):
    assert parse_duration(text) == minutes


@pytest.mark.parametrize(
    ("text", "when"),
    [("tomorrow", "tomorrow"), ("next week please", "next_week"), ("on friday", "weekday:friday"),
     ("on 2026-03-11", "date:2026-03-11"), ("on 5th april", "monthday:4-5"), ("soon", None)],
)  # fmt: skip
def test_when(text, when):
    assert parse_when(text) == when


def test_age_and_people():
    assert parse_age_days("older than 2 weeks") == 14
    assert parse_age_days("older than a month") == 30
    assert split_people("Rahul, Priya and sara@x.example") == ["Rahul", "Priya", "sara@x.example"]


def test_email_addresses_keep_their_dots():
    spec = parse("Share the onboarding guide with sara@harborline.example.")
    assert spec.recipients == ["sara@harborline.example"]


def test_refuses_to_delete_without_a_sender():
    with pytest.raises(ParseError, match="never across the whole inbox"):
        parse("delete all emails older than 30 days")
