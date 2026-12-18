import pytest

from taskpilot.audit import AuditLog, verify
from taskpilot.executor import (
    Decision,
    Executor,
    FaultInjector,
    approve_all,
    deny_all,
    resolve,
)
from taskpilot.parser import EXAMPLES, parse
from taskpilot.planner import Planner

REPORT, MEETING, LOG, CLEANUP, SHARE, FOLLOWUP = EXAMPLES


def run(ws, registry, goal, approver=approve_all, **kwargs):
    plan = Planner(ws.now, ws.owner.name).plan(goal, parse(goal))
    audit = AuditLog("run-1")
    executor = Executor(registry, ws, approver, audit, sleep=lambda s: None, **kwargs)
    return executor.run(plan), audit


def test_resolve_keeps_types_and_interpolates():
    outputs = {"a": {"ids": ["x", "y"], "best": {"name": "Q3"}}}
    assert resolve("${a.ids}", outputs) == ["x", "y"]
    assert resolve("${a.ids.1}", outputs) == "y"
    assert resolve({"s": "Summary: ${a.best.name}"}, outputs) == {"s": "Summary: Q3"}


def test_resolve_missing_path_is_an_error():
    with pytest.raises(Exception, match="no 'nope'"):
        resolve("${a.nope}", {"a": {}})


@pytest.mark.parametrize("goal", EXAMPLES)
def test_examples_succeed_with_approval(ws, registry, goal):
    record, audit = run(ws, registry, goal)
    assert record.status == "succeeded", [(r.step_id, r.error) for r in record.results]
    assert verify(audit.entries) is None


def test_report_email_contains_the_real_totals(ws, registry):
    run(ws, registry, REPORT)
    [sent] = ws.sent
    assert sent.to == ["priya@bluepeak.example"]
    assert "Total Amount: 666,500.00" in sent.body


def test_denied_approval_stops_only_the_gated_step(ws, registry):
    record, audit = run(ws, registry, REPORT, approver=deny_all)
    status = {r.step_id: r.status for r in record.results}
    assert status["draft"] == "succeeded"  # drafting needs no approval
    assert status["send"] == "rejected"
    assert record.status == "rejected"
    assert ws.sent == []
    assert [e["event"] for e in audit.entries].count("approval_denied") == 1


@pytest.mark.parametrize("goal", EXAMPLES)
def test_nothing_outward_happens_without_approval(ws, registry, goal):
    before = (len(ws.sent), len(ws.events), sum(e.trashed for e in ws.emails),
              sum(len(f.shared_with) for f in ws.files))  # fmt: skip
    run(ws, registry, goal, approver=deny_all)
    after = (len(ws.sent), len(ws.events), sum(e.trashed for e in ws.emails),
             sum(len(f.shared_with) for f in ws.files))  # fmt: skip
    assert before == after


def test_approver_sees_resolved_arguments(ws, registry):
    seen = []

    def approver(request):
        seen.append(request)
        return Decision(True, "test")

    run(ws, registry, CLEANUP, approver=approver)
    [request] = seen
    assert request.tool.name == "gmail.delete_emails"
    assert request.args == {"ids": ["m-101", "m-102", "m-104"]}


def test_failure_skips_dependents_but_not_other_branches(ws, registry):
    ws.files = [f for f in ws.files if f.id != "doc-budget-notes"]  # notes doc is gone
    record, _ = run(ws, registry, FOLLOWUP)
    status = {r.step_id: r.status for r in record.results}
    assert status["find_meeting"] == "succeeded"  # independent branch still ran
    assert status["find_notes"] == "failed"
    assert status["read_notes"] == status["draft"] == status["send"] == "skipped"
    assert record.status == "failed"


def test_transient_errors_are_retried(ws, registry):
    record, audit = run(ws, registry, SHARE, faults=FaultInjector(0.5, seed=3, where="before"))
    assert record.status == "succeeded"
    assert any(r.attempts > 1 for r in record.results)
    assert any(e["event"] == "attempt_failed" for e in audit.entries)


def test_permanent_errors_are_not_retried(ws, registry):
    record, _ = run(ws, registry, "Email the Q1 sales summary to Priya")
    find = next(r for r in record.results if r.step_id == "find_sheet")
    assert find.status == "failed" and find.attempts == 1


def test_lost_replies_do_not_duplicate_actions(ws, registry):
    # Every write's reply is lost once in a while; retries reuse the idempotency key.
    for seed in range(10):
        ws_copy = ws.model_copy(deep=True)
        run(ws_copy, registry, REPORT, faults=FaultInjector(0.4, seed=seed, where="after"))
        assert len(ws_copy.sent) <= 1
        assert len(ws_copy.drafts) <= 1


def test_without_keys_lost_replies_can_duplicate(ws, registry):
    duplicates = 0
    for seed in range(10):
        ws_copy = ws.model_copy(deep=True)
        run(ws_copy, registry, MEETING, use_idempotency_keys=False,
            faults=FaultInjector(0.4, seed=seed, where="after"))  # fmt: skip
        duplicates += len(ws_copy.events) - 5 > 1
    assert duplicates > 0  # this is the failure the keys prevent


def test_audit_tampering_is_detected(ws, registry):
    _, audit = run(ws, registry, CLEANUP)
    entries = [dict(e) for e in audit.entries]
    assert verify(entries) is None
    entries[3]["data"] = {"by": "someone else"}
    assert "changed" in verify(entries)
    assert verify(audit.entries[:2] + audit.entries[3:]) is not None  # a deleted entry
    renumbered = [dict(e) for e in audit.entries[:2] + audit.entries[3:]]
    for i, e in enumerate(renumbered, start=1):
        e["seq"] = i
    assert "follow" in verify(renumbered) or "changed" in verify(renumbered)


def test_approval_preview_shows_the_email_not_the_draft_id(ws, registry):
    seen = []

    def approver(request):
        seen.append(request)
        return Decision(False, "test")

    run(ws, registry, REPORT, approver=approver)
    [request] = seen
    assert request.args == {"draft_id": "draft-1"}
    assert request.preview["to"] == ["priya@bluepeak.example"]
    assert "Total Amount: 666,500.00" in request.preview["body"]


def test_delete_preview_lists_the_emails(ws, registry):
    seen = []
    run(ws, registry, CLEANUP, approver=lambda r: seen.append(r) or Decision(False, "test"))
    assert seen[0].preview["count"] == 3
    assert all("news@designweekly.example" in line for line in seen[0].preview["emails"])


def test_fault_rate_is_the_share_of_calls_that_fail():
    faults = FaultInjector(0.3, seed=1)
    failed = 0
    for _ in range(10_000):
        try:
            faults.before_call()
            faults.after_call()
        except Exception:
            failed += 1
    assert 0.28 < failed / 10_000 < 0.32
