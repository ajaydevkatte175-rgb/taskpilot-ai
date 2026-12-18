"""Measure the parser, the plans and the executor on the labelled goals.

    uv run python scripts/evaluate.py

Everything is deterministic: the workspace is a fixture and faults come from seeded
random generators, so the numbers in the README can be reproduced exactly.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

from taskpilot.audit import AuditLog
from taskpilot.evalset import load, score
from taskpilot.executor import Executor, FaultInjector, approve_all, deny_all
from taskpilot.parser import EXAMPLES, ParseError, parse
from taskpilot.planner import Planner, PlanningError, check_against_tools
from taskpilot.store import fixture_text
from taskpilot.tools import Workspace, default_registry

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = default_registry()


def fresh() -> Workspace:
    return Workspace.model_validate_json(fixture_text())


def plan_for(goal: str, ws: Workspace):
    spec = parse(goal)
    return Planner(ws.now, ws.owner.name).plan(goal, spec)


def execute(goal, approver=approve_all, faults=None, keys=True, attempts=None):
    ws = fresh()
    plan = plan_for(goal, ws)
    if attempts is not None:
        plan = plan.model_copy(deep=True)
        for step in plan.steps:
            step.max_attempts = attempts
    executor = Executor(
        REGISTRY, ws, approver, AuditLog("eval"), faults=faults,
        sleep=lambda s: None, use_idempotency_keys=keys,
    )  # fmt: skip
    return executor.run(plan), ws


def effects(ws: Workspace) -> Counter:
    """Counts of everything a run can change, to compare two runs."""
    return Counter(
        drafts=len(ws.drafts),
        sent=len(ws.sent),
        events=len(ws.events),
        trashed=sum(e.trashed for e in ws.emails),
        read=sum(not e.unread for e in ws.emails),
        shares=sum(len(f.shared_with) for f in ws.files),
        rows=sum(len(f.rows) for f in ws.files),
    )


def pct(part: int, whole: int) -> str:
    return f"{part}/{whole} ({100 * part / whole:.0f}%)" if whole else "0/0"


def section(title: str) -> None:
    print(f"\n## {title}\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seeds", type=int, default=50)
    parser.add_argument("--rate", type=float, default=0.3)
    args = parser.parse_args()

    rows = load(ROOT / "data" / "eval_goals.jsonl")
    outcomes = score(rows)

    section("Parser")
    by_intent: dict[str, list[bool]] = defaultdict(list)
    for o in outcomes:
        by_intent[o.intent].append(o.correct)
    print("| expected | correct |\n|---|---|")
    for intent, results in sorted(by_intent.items()):
        print(f"| {intent} | {pct(sum(results), len(results))} |")
    print(f"| **all** | **{pct(sum(o.correct for o in outcomes), len(outcomes))}** |")
    misses = [o for o in outcomes if not o.correct]
    if misses:
        print("\nMissed:")
        for o in misses:
            print(f'- "{o.goal}" -> {o.got[:110]}')

    section("Plans and runs (auto-approve, fresh workspace each time)")
    plannable = [o.goal for o in outcomes if o.correct and o.intent != "refuse"]
    valid, statuses, failures = 0, Counter(), Counter()
    for goal in plannable:
        try:
            plan = plan_for(goal, fresh())
        except (ParseError, PlanningError) as exc:
            failures[f"planning: {exc}"] += 1
            continue
        if check_against_tools(plan, REGISTRY):
            failures["plan does not match the tools"] += 1
            continue
        valid += 1
        record, _ = execute(goal)
        statuses[record.status] += 1
        if record.status != "succeeded":
            failed = next(r for r in record.results if r.status == "failed")
            failures[f"{failed.step_id}: {failed.error}"] += 1
    print(f"Correctly parsed goals that should run: {len(plannable)}")
    print(f"Plans that pass the registry check: {pct(valid, len(plannable))}")
    print(f"Runs that succeeded: {pct(statuses['succeeded'], valid)}")
    if failures:
        print("\nWhy the others stopped:")
        for reason, count in failures.most_common():
            print(f"- {count} x {reason}")

    section("Approval gate (every approval refused)")
    changed_outward = 0
    for goal in plannable:
        before = effects(fresh())
        _, ws = execute(goal, approver=deny_all)
        after = effects(ws)
        outward = {k: after[k] - before[k] for k in ("sent", "events", "trashed", "shares")}
        changed_outward += any(outward.values())
    print(
        f"Runs that sent, deleted, shared or invited anything: {changed_outward}/{len(plannable)}"
    )

    section(f"Injected faults: {args.rate:.0%} of tool calls fail, {args.seeds} seeds per goal")
    print("| | runs succeeded |\n|---|---|")
    for label, attempts in (("no retries (1 attempt)", 1), ("retries (up to 3 attempts)", None)):
        ok = total = 0
        for goal in EXAMPLES:
            for seed in range(args.seeds):
                record, _ = execute(goal, faults=FaultInjector(args.rate, seed), attempts=attempts)
                ok += record.status == "succeeded"
                total += 1
        print(f"| {label} | {pct(ok, total)} |")

    section(f"Lost replies: {args.rate:.0%} of calls act but lose the reply, retries on")
    print("| | runs with a repeated action |\n|---|---|")
    clean = {goal: effects(execute(goal)[1]) for goal in EXAMPLES}
    for label, keys in (("without idempotency keys", False), ("with idempotency keys", True)):
        dup = total = 0
        kinds = Counter()
        for goal in EXAMPLES:
            for seed in range(args.seeds):
                faults = FaultInjector(args.rate, seed, where="after")
                record, ws = execute(goal, faults=faults, keys=keys)
                if record.status != "succeeded":
                    continue
                extra = {k: v for k, v in (effects(ws) - clean[goal]).items() if v > 0}
                dup += bool(extra)
                kinds.update(extra.keys())
                total += 1
        detail = ", ".join(f"{k} {v}" for k, v in kinds.most_common()) or "none"
        print(f"| {label} | {pct(dup, total)} of successful runs; extra: {detail} |")


if __name__ == "__main__":
    main()
