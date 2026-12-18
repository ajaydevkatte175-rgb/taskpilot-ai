"""An append-only JSON Lines audit log where each entry includes the hash of the previous one.

Editing or deleting an entry breaks every hash after it, so `verify` can tell whether a
log has been changed since it was written. It can't stop someone rewriting the whole file
and recomputing the hashes; for that the latest hash would have to be kept somewhere else.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
MAX_TEXT = 300


def _clip(value: Any) -> Any:
    """Keep log entries readable: long strings are cut, with the full length noted."""
    if isinstance(value, str) and len(value) > MAX_TEXT:
        return f"{value[:MAX_TEXT]}... (+{len(value) - MAX_TEXT} chars)"
    if isinstance(value, list):
        return [_clip(v) for v in value]
    if isinstance(value, dict):
        return {k: _clip(v) for k, v in value.items()}
    return value


def _digest(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def fingerprint(value: Any) -> str:
    """SHA-256 of a value's canonical JSON, to tie an approval to the exact arguments."""
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


class AuditLog:
    def __init__(
        self,
        run_id: str,
        path: Path | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.run_id = run_id
        self.path = path
        self.clock = clock
        self.entries: list[dict[str, Any]] = []
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, event: str, step: str | None = None, **data: Any) -> dict[str, Any]:
        entry = {
            "seq": len(self.entries) + 1,
            "ts": self.clock().isoformat(),
            "run_id": self.run_id,
            "event": event,
            "step": step,
            "data": _clip(json.loads(json.dumps(data, default=str))),
            "prev": self.entries[-1]["hash"] if self.entries else GENESIS,
        }
        entry["hash"] = _digest(entry)
        self.entries.append(entry)
        if self.path is not None:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry


def read(path: Path) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def verify(entries: list[dict[str, Any]]) -> str | None:
    """None if the chain is intact, otherwise a description of the first break."""
    prev = GENESIS
    for i, entry in enumerate(entries, start=1):
        if entry.get("seq") != i:
            return f"entry {i}: sequence number is {entry.get('seq')}, expected {i}"
        if entry.get("prev") != prev:
            return f"entry {i}: does not follow entry {i - 1}"
        if _digest(entry) != entry.get("hash"):
            return f"entry {i}: contents changed after it was written"
        prev = entry["hash"]
    return None
