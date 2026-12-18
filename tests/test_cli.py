import json

import pytest
from typer.testing import CliRunner

from taskpilot.cli import app, digest
from taskpilot.parser import EXAMPLES

REPORT = EXAMPLES[0]
runner = CliRunner()


@pytest.fixture
def cli(tmp_path):
    def invoke(*args, input=None):
        args = ["--state-dir", str(tmp_path), *args]
        return runner.invoke(app, args, input=input, env={"COLUMNS": "160"})

    invoke.root = tmp_path
    return invoke


def test_examples_and_tools(cli):
    assert cli("examples").output.splitlines() == EXAMPLES
    schemas = json.loads(cli("tools", "--json").output)
    assert len(schemas) == 15
    assert all(s["inputSchema"]["type"] == "object" for s in schemas)


def test_plan_prints_steps_and_marks_approval(cli):
    result = cli("plan", REPORT)
    assert result.exit_code == 0
    assert "gmail.send_email" in result.output and "needed" in result.output


def test_approve_in_the_terminal_sends(cli):
    result = cli("run", REPORT, input="y\n")
    assert result.exit_code == 0, result.output
    assert "Total Amount: 666,500.00" in result.output  # the approval panel shows the email
    assert "Sent (1)" in cli("state").output


def test_saying_no_sends_nothing(cli):
    result = cli("run", REPORT, input="n\n")
    assert result.exit_code == 1
    assert "rejected" in result.output
    assert "Sent (0)" in cli("state").output


def test_no_input_counts_as_no(cli):
    result = cli("run", "Delete Design Weekly newsletters older than 30 days")
    assert result.exit_code == 1
    assert "no answer from the terminal" in result.output
    assert "in trash" not in cli("state").output


def test_saved_plan_runs_and_history_shows_it(cli, tmp_path):
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(cli("plan", REPORT, "--json").output, encoding="utf-8")
    assert cli("run", "--plan-file", str(plan_file), "--yes").exit_code == 0
    assert "succeeded" in cli("history").output
    shown = cli("show", "last").output
    assert "approved by" in shown and "auto-approve flag" in shown
    assert "chain intact" in shown


def test_edited_plan_with_unknown_tool_is_refused(cli, tmp_path):
    plan = json.loads(cli("plan", REPORT, "--json").output)
    plan["steps"][-1]["tool"] = "gmail.send_everything"
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    result = cli("run", "--plan-file", str(plan_file), "--yes")
    assert result.exit_code == 2
    assert "unknown tool" in result.output


def test_verify_catches_an_edited_log(cli):
    cli("run", REPORT, "--yes")
    assert cli("verify").exit_code == 0
    [log] = (cli.root / "audit").glob("*.jsonl")
    log.write_text(log.read_text(encoding="utf-8").replace("auto-approve", "someone"), "utf-8")
    result = cli("verify")
    assert result.exit_code == 1
    assert "has been changed" in result.output


def test_bad_input(cli):
    assert cli("run", "What's the weather?").exit_code == 2
    assert cli("run", REPORT, "--yes", "--deny").exit_code == 2
    assert cli("run").exit_code == 2
    assert cli("show", "nope").exit_code == 2


def test_flaky_runs_report_attempts(cli):
    result = cli("run", REPORT, "--yes", "--flaky", "0.5", "--seed", "2")
    assert "attempts)" in result.output


def test_reset_all(cli):
    cli("run", REPORT, "--yes")
    cli("reset", "--all")
    assert "No runs yet" in cli("history").output
    assert "Sent (0)" in cli("state").output


def test_digest():
    out = {"count": 2, "best": {"name": "Q3"}, "ids": ["a", "b"], "rows": [[1], [2], [3]]}
    assert digest(out) == "count=2 best=Q3 ids=a, b rows=[3]"
