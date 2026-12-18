from datetime import date, datetime

import pytest

from taskpilot.models import Plan, Step
from taskpilot.parser import EXAMPLES, parse
from taskpilot.planner import Planner, PlanningError, check_against_tools, date_window

MONDAY = date(2026, 3, 2)


@pytest.fixture
def planner():
    return Planner(datetime(2026, 3, 2, 9), "Meera Iyer")


@pytest.mark.parametrize("goal", EXAMPLES)
def test_every_example_gives_a_valid_plan(planner, registry, goal):
    plan = planner.plan(goal, parse(goal))
    assert check_against_tools(plan, registry) == []


def test_report_plan_shape(planner):
    plan = planner.plan("g", parse("Email the Q3 sales summary to Priya and dev@bluepeak.example"))
    assert plan.levels() == [["lookup_1", "find_sheet"], ["read_sheet"], ["summarise"],
                             ["draft"], ["send"]]  # fmt: skip
    draft = plan.step("draft")
    assert draft.args["to"] == ["${lookup_1.email}", "dev@bluepeak.example"]
    assert draft.args["body"].endswith("Meera")


def test_followup_plan_fans_in(planner):
    plan = planner.plan("g", parse(EXAMPLES[-1]))
    assert plan.levels()[0] == ["find_meeting", "find_notes"]
    assert set(plan.step("draft").depends_on) == {"find_meeting", "read_notes"}


def test_cleanup_requires_at_least_one_match(planner):
    plan = planner.plan("g", parse("Delete Design Weekly newsletters older than 30 days"))
    assert plan.step("find_emails").args["min_results"] == 1


@pytest.mark.parametrize(
    ("when", "start", "end"),
    [
        ("today", MONDAY, MONDAY),
        ("tomorrow", date(2026, 3, 3), date(2026, 3, 3)),
        ("this_week", MONDAY, date(2026, 3, 6)),
        ("next_week", date(2026, 3, 9), date(2026, 3, 13)),
        ("weekday:monday", MONDAY, MONDAY),
        ("weekday:friday", date(2026, 3, 6), date(2026, 3, 6)),
        ("monthday:3-12", date(2026, 3, 12), date(2026, 3, 12)),
        ("monthday:1-5", date(2027, 1, 5), date(2027, 1, 5)),
    ],
)
def test_date_window(when, start, end):
    assert date_window(when, MONDAY) == (start, end)


def test_dates_in_the_past_and_impossible_dates():
    with pytest.raises(PlanningError, match="in the past"):
        date_window("date:2026-02-01", MONDAY)
    with pytest.raises(PlanningError, match="no such date"):
        date_window("monthday:2-30", MONDAY)


def test_check_against_tools_finds_problems(registry):
    plan = Plan(
        goal="hand-written",
        steps=[
            Step(id="a", tool="gmail.search_emails", args={"folder": "spam"}),
            Step(id="b", tool="gmail.send_email", args={}),
            Step(id="c", tool="shell.run", args={"cmd": "rm -rf /"}),
        ],
    )
    problems = check_against_tools(plan, registry)
    assert any("no argument(s) ['folder']" in p for p in problems)
    assert any("needs ['draft_id']" in p for p in problems)
    assert any("unknown tool 'shell.run'" in p for p in problems)
