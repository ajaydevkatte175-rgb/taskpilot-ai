"""Score the parser against a labelled set of goals (data/eval_goals.jsonl)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .parser import ParseError, parse, spec_from_dict

# The file search ignores these words, so "vendor invoice tracker sheet" and
# "vendor invoice tracker" find the same file and count as the same answer.
_GENERIC = {"sheet", "spreadsheet", "doc", "document", "file"}


def comparable(spec: dict[str, Any]) -> dict[str, Any]:
    out = dict(spec)
    for key in ("sheet", "file"):
        if key in out:
            words = out[key].split()
            while len(words) > 1 and words[-1].lower() in _GENERIC:
                words.pop()
            out[key] = " ".join(words)
    return out


@dataclass
class Outcome:
    goal: str
    intent: str  # expected intent, or "refuse" for goals that should be refused
    correct: bool
    got: str


def load(path: Path) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def score(rows: list[dict[str, Any]]) -> list[Outcome]:
    outcomes = []
    for row in rows:
        try:
            spec, error = parse(row["goal"]), None
        except ParseError as exc:
            spec, error = None, str(exc)
        if "expect" in row:
            expected = spec_from_dict(row["expect"]).model_dump()
            correct = spec is not None and comparable(spec.model_dump()) == comparable(expected)
            intent = expected["intent"]
        else:
            correct = error is not None and row["expect_error"].lower() in error.lower()
            intent = "refuse"
        got = json.dumps(spec.model_dump()) if spec is not None else f"error: {error}"
        outcomes.append(Outcome(row["goal"], intent, correct, got))
    return outcomes
