import re
from datetime import datetime

import pytest

from taskpilot.tools import NotFound, ToolError

MCP_NAME = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def test_schemas_follow_the_mcp_tool_shape(registry):
    for schema in registry.schemas():
        assert MCP_NAME.match(schema["name"])
        assert schema["inputSchema"]["type"] == "object"
        assert set(schema["annotations"]) >= {
            "readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"
        }  # fmt: skip


def test_approval_is_needed_exactly_for_outward_or_destructive_actions(registry):
    gated = {t.name for t in registry if t.needs_approval}
    assert gated == {
        "gmail.send_email", "gmail.delete_emails", "drive.share_file", "calendar.create_event"
    }  # fmt: skip


def test_search_emails_filters(call):
    unread = call("gmail.search_emails", sender="printhub", unread_only=True)
    assert unread["ids"] == ["m-108", "m-109"]
    old = call("gmail.search_emails", sender="Design Weekly", older_than_days=30)
    assert old["ids"] == ["m-101", "m-102", "m-104"]
    with pytest.raises(NotFound, match="no emails from 'nobody'"):
        call("gmail.search_emails", sender="nobody", min_results=1)


def test_send_twice_sends_once(call, ws):
    draft = call("gmail.draft_email", to=["a@b.example"], subject="s", body="b")
    first = call("gmail.send_email", draft_id=draft["draft_id"])
    second = call("gmail.send_email", draft_id=draft["draft_id"])
    assert first == second and len(ws.sent) == 1


def test_draft_rejects_names_as_addresses(call):
    with pytest.raises(ToolError, match="not email addresses"):
        call("gmail.draft_email", to=["Priya"], subject="s", body="b")


def test_idempotency_key_returns_the_first_result(call, ws):
    a = call("sheets.append_rows", "run1:append", file_id="sheet-vendor-invoices",
             rows=[["2026-03-02", "x@y.example", "hello"]])  # fmt: skip
    b = call("sheets.append_rows", "run1:append", file_id="sheet-vendor-invoices",
             rows=[["2026-03-02", "x@y.example", "hello"]])  # fmt: skip
    assert a == b
    assert len(ws.file("sheet-vendor-invoices").rows) == 3


def test_file_search_needs_every_word(call):
    assert call("drive.search_files", query="Q3 sales", kind="sheet")["best"]["id"] == (
        "sheet-q3-sales"
    )
    with pytest.raises(NotFound):
        call("drive.search_files", query="Q1 sales", kind="sheet")
    assert call("drive.search_files", query="budget review notes")["count"] == 1


def test_append_checks_width(call):
    with pytest.raises(ToolError, match="3 columns"):
        call("sheets.append_rows", file_id="sheet-vendor-invoices", rows=[["only one"]])


def test_contact_lookup(call):
    assert call("contacts.lookup", name="priya")["email"] == "priya@bluepeak.example"
    assert call("contacts.lookup", name="Sam Patel")["email"] == "sam@bluepeak.example"
    with pytest.raises(ToolError, match="could be Sam Patel"):
        call("contacts.lookup", name="Sam")
    with pytest.raises(NotFound):
        call("contacts.lookup", name="Zoya")


def test_free_slot_skips_busy_times_and_the_past(call, ws):
    slot = call("calendar.find_free_slot", duration_minutes=30,
                start_date="2026-03-02", end_date="2026-03-02")  # fmt: skip
    # 09:00 is now; 10:00-11:00 is a client call; 09:00-09:30 fits first
    assert slot["start"] == "2026-03-02T09:00:00"
    long = call("calendar.find_free_slot", duration_minutes=90,
                start_date="2026-03-02", end_date="2026-03-02")  # fmt: skip
    assert long["start"] == "2026-03-02T11:00:00"
    weekend = "2026-03-07"
    with pytest.raises(NotFound):
        call("calendar.find_free_slot", duration_minutes=30, start_date=weekend, end_date=weekend)


def test_create_event_validates_times(call):
    with pytest.raises(ToolError, match="end must be after start"):
        call("calendar.create_event", title="x", start=datetime(2026, 3, 9, 10).isoformat(),
             end=datetime(2026, 3, 9, 9).isoformat())  # fmt: skip


def test_summarise_rows(call):
    out = call("report.summarise_rows", name="T", columns=["Month", "Amount"],
               rows=[["Jan", 10], ["Jan", "5"], ["Feb", 1.5]])  # fmt: skip
    assert out["total"] == 16.5
    assert "- Jan: 15.00" in out["text"]


def test_unknown_arguments_are_rejected(call):
    with pytest.raises(ToolError, match="invalid arguments"):
        call("gmail.search_emails", sender="x", folder="spam")
