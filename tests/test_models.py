import pytest
from pydantic import ValidationError

from taskpilot.models import Plan, Step, refs_in


def plan(*steps):
    return Plan(goal="g", steps=list(steps))


def test_levels_group_steps_that_can_run_together():
    p = plan(
        Step(id="a", tool="t"),
        Step(id="b", tool="t"),
        Step(id="c", tool="t", depends_on=["a", "b"], args={"x": "${a.id}", "y": "${b.id}"}),
        Step(id="d", tool="t", depends_on=["c"]),
    )
    assert p.levels() == [["a", "b"], ["c"], ["d"]]


def test_cycle_is_rejected():
    with pytest.raises(ValidationError, match="cycle"):
        plan(Step(id="a", tool="t", depends_on=["b"]), Step(id="b", tool="t", depends_on=["a"]))


def test_unknown_dependency_is_rejected():
    with pytest.raises(ValidationError, match="unknown step"):
        plan(Step(id="a", tool="t", depends_on=["nope"]))


def test_self_dependency_and_duplicate_ids():
    with pytest.raises(ValidationError, match="itself"):
        plan(Step(id="a", tool="t", depends_on=["a"]))
    with pytest.raises(ValidationError, match="duplicate"):
        plan(Step(id="a", tool="t"), Step(id="a", tool="t"))


def test_reference_must_point_to_an_ancestor():
    with pytest.raises(ValidationError, match="does not depend on"):
        plan(Step(id="a", tool="t"), Step(id="b", tool="t", args={"x": "${a.id}"}))


def test_reference_through_an_indirect_dependency_is_fine():
    p = plan(
        Step(id="a", tool="t"),
        Step(id="b", tool="t", depends_on=["a"]),
        Step(id="c", tool="t", depends_on=["b"], args={"x": "id ${a.id}"}),
    )
    assert p.ancestors()["c"] == {"a", "b"}


def test_bad_step_id_and_extra_fields():
    with pytest.raises(ValidationError, match="lowercase"):
        Step(id="Find Sheet", tool="t")
    with pytest.raises(ValidationError):
        Step(id="a", tool="t", run_as="root")


def test_refs_in_nested_values():
    assert refs_in({"to": ["${a.email}", "x@y.example"], "body": "Hi ${b.name}"}) == {"a", "b"}
