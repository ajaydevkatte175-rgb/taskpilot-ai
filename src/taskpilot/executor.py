"""Run a plan: fill in references, ask for approval where needed, retry what is safe.

Steps run one at a time in dependency order. A step whose dependency didn't succeed is
skipped, so a failure or a "no" stops only the steps that needed it. Every write carries an
idempotency key made from the run and step ids, so a retry after a lost response returns
the first result instead of doing the action twice.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .audit import AuditLog, fingerprint
from .models import REF, Plan, RunRecord, StepResult
from .tools.base import Registry, Tool, ToolContext, ToolError, TransientToolError
from .tools.workspace import Workspace

# ---------------------------------------------------------------- references


def _lookup(outputs: dict[str, dict[str, Any]], step_id: str, path: str) -> Any:
    value: Any = outputs[step_id]
    for part in [p for p in path.split(".") if p]:
        try:
            value = value[int(part)] if isinstance(value, list) else value[part]
        except (KeyError, IndexError, ValueError, TypeError):
            raise ToolError(f"${{{step_id}{path}}}: no '{part}' in that step's output") from None
    return value


def resolve(value: Any, outputs: dict[str, dict[str, Any]]) -> Any:
    """Replace ${step.path} with values from earlier outputs. A string that is only a
    reference keeps the value's type (a list stays a list); a reference inside other text
    is converted to text."""
    if isinstance(value, str):
        whole = REF.fullmatch(value)
        if whole:
            return _lookup(outputs, whole.group(1), whole.group(2))
        return REF.sub(lambda m: str(_lookup(outputs, m.group(1), m.group(2))), value)
    if isinstance(value, list):
        return [resolve(v, outputs) for v in value]
    if isinstance(value, dict):
        return {k: resolve(v, outputs) for k, v in value.items()}
    return value


# ------------------------------------------------------------------ approval


@dataclass(frozen=True)
class ApprovalRequest:
    step_id: str
    tool: Tool
    args: dict[str, Any]
    preview: dict[str, Any]  # what will happen, in readable terms


@dataclass(frozen=True)
class Decision:
    approved: bool
    by: str


Approver = Callable[[ApprovalRequest], Decision]


def approve_all(_: ApprovalRequest) -> Decision:
    return Decision(True, "auto-approve flag")


def deny_all(_: ApprovalRequest) -> Decision:
    return Decision(False, "deny flag")


# -------------------------------------------------------------------- faults


class FaultInjector:
    """Makes tool calls fail at random, for demos and tests.

    'before' fails before the tool runs, like a timeout on the way out. 'after' lets the
    tool run and then loses the reply, the case where a naive retry repeats the action."""

    def __init__(self, rate: float, seed: int = 0, where: str = "both") -> None:
        if not 0 <= rate < 1:
            raise ValueError("rate must be in [0, 1)")
        self.rate = rate
        self.where = where
        self.rng = random.Random(seed)

    def maybe_fail(self, moment: str) -> None:
        if self.where in (moment, "both") and self.rng.random() < self.rate:
            what = "request timed out" if moment == "before" else "reply lost after the action"
            raise TransientToolError(f"simulated failure: {what}")


# ------------------------------------------------------------------ executor


class Executor:
    def __init__(
        self,
        registry: Registry,
        workspace: Workspace,
        approver: Approver,
        audit: AuditLog,
        *,
        faults: FaultInjector | None = None,
        sleep: Callable[[float], None] = time.sleep,
        backoff_seconds: float = 0.2,
        use_idempotency_keys: bool = True,
    ) -> None:
        self.registry = registry
        self.workspace = workspace
        self.approver = approver
        self.audit = audit
        self.faults = faults
        self.sleep = sleep
        self.backoff = backoff_seconds
        self.use_keys = use_idempotency_keys

    def run(self, plan: Plan, goal: str | None = None, spec: dict | None = None) -> RunRecord:
        run_id = self.audit.run_id
        record = RunRecord(
            run_id=run_id,
            goal=goal or plan.goal,
            spec=spec,
            plan=plan,
            started_at=datetime.now(UTC),
        )
        self.audit.record("run_started", goal=record.goal, plan=plan.model_dump())
        outputs: dict[str, dict[str, Any]] = {}
        results: dict[str, StepResult] = {}

        for level in plan.levels():
            for step_id in level:
                step = plan.step(step_id)
                blocked = [d for d in step.depends_on if results[d].status != "succeeded"]
                if blocked:
                    result = StepResult(
                        step_id=step.id,
                        tool=step.tool,
                        status="skipped",
                        error=f"needs {', '.join(blocked)}, which did not succeed",
                    )
                    self.audit.record("step_skipped", step.id, reason=result.error)
                else:
                    result = self._run_step(step, outputs, run_id)
                results[step.id] = result
                record.results.append(result)
                if result.status == "succeeded" and result.output is not None:
                    outputs[step.id] = result.output

        statuses = {r.status for r in record.results}
        if "failed" in statuses:
            record.status = "failed"
        elif "rejected" in statuses:
            record.status = "rejected"
        else:
            record.status = "succeeded"
        record.finished_at = datetime.now(UTC)
        self.audit.record("run_finished", status=record.status)
        return record

    def _run_step(self, step, outputs, run_id: str) -> StepResult:
        result = StepResult(step_id=step.id, tool=step.tool, status="failed")
        try:
            tool = self.registry.get(step.tool)
            args = resolve(step.args, outputs)
            # bad arguments fail here, before any approval or call
            preview = tool.describe(args, ToolContext(self.workspace))
        except ToolError as exc:
            result.error = str(exc)
            self.audit.record("step_failed", step.id, tool=step.tool, error=result.error)
            return result

        if tool.needs_approval:
            self.audit.record(
                "approval_requested", step.id, tool=tool.name, args=args, preview=preview,
                args_sha256=fingerprint(args),
            )  # fmt: skip
            decision = self.approver(ApprovalRequest(step.id, tool, args, preview))
            if not decision.approved:
                result.status = "rejected"
                result.error = f"not approved ({decision.by})"
                self.audit.record("approval_denied", step.id, by=decision.by)
                return result
            result.approved_by = decision.by
            self.audit.record("approval_granted", step.id, by=decision.by)

        key = f"{run_id}:{step.id}" if self.use_keys else None
        ctx = ToolContext(self.workspace, idempotency_key=key)
        self.audit.record("step_started", step.id, tool=tool.name, args=args)
        for attempt in range(1, step.max_attempts + 1):
            result.attempts = attempt
            try:
                if self.faults:
                    self.faults.maybe_fail("before")
                output = tool.call(args, ctx)
                if self.faults:
                    self.faults.maybe_fail("after")
            except TransientToolError as exc:
                result.error = str(exc)
                self.audit.record("attempt_failed", step.id, attempt=attempt, error=str(exc))
                if attempt < step.max_attempts:
                    self.sleep(self.backoff * 2 ** (attempt - 1))
                continue
            except ToolError as exc:
                result.error = str(exc)
                break
            except Exception as exc:  # a bug in a tool: record it, don't crash the run
                result.error = f"{type(exc).__name__}: {exc}"
                break
            result.status = "succeeded"
            result.output = output
            result.error = None
            self.audit.record("step_succeeded", step.id, attempts=attempt, output=output)
            return result
        self.audit.record("step_failed", step.id, attempts=result.attempts, error=result.error)
        return result
