"""Tests verifying exact compatibility with sample_calls.json, GET /tools, and POST /reset."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import DEFAULT_DATA_DIR
from tests.conftest import call_tool, read_log_entries

SAMPLE_CALLS = json.loads(
    (DEFAULT_DATA_DIR / "sample_calls.json").read_text(encoding="utf-8")
)


# Every example in data/sample_calls.json defines the canonical contract for data keys,
# sorting, null handling, and ID shapes; our responses must match it byte-for-byte.
def test_every_sample_call_exact_match(client: TestClient) -> None:
    for sample in SAMPLE_CALLS:
        req = sample["request"]
        actual = call_tool(
            client,
            sample["tool"],
            req["caller_id"],
            req["role"],
            req["args"],
        )
        assert actual == sample["response"], (
            f"Mismatch on sample tool {sample['tool']}: {actual} != {sample['response']}"
        )


# GET /tools must expose all 8 tools with JSON Schemas (types, enums, required, formats)
# and LLM-oriented descriptions explaining when to call, when not to, and error handling.
def test_get_tools_metadata_and_schemas(client: TestClient) -> None:
    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["ok"] is True

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == root.json()

    resp = client.get("/tools")
    assert resp.status_code == 200
    payload = resp.json()
    tools = {t["name"]: t for t in payload["tools"]}
    expected_names = {
        "list_students",
        "get_roadmap",
        "list_sessions",
        "get_progress",
        "search_faqs",
        "reschedule_session",
        "escalate_to_coach",
        "log_feedback",
    }
    assert set(tools.keys()) == expected_names

    for name, tool in tools.items():
        desc = tool["description"]
        assert "WHEN TO CALL:" in desc
        assert "WHEN NOT TO CALL:" in desc
        for err_code in ("forbidden", "not_found", "invalid_request", "needs_clarification"):
            assert err_code in desc, f"{name} description missing guidance for {err_code}"

        schema = tool["parameters"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert isinstance(schema["required"], list)

    assert tools["list_sessions"]["parameters"]["properties"]["status"]["enum"] == [
        "upcoming",
        "past",
    ]
    assert tools["get_progress"]["parameters"]["properties"]["from"]["format"] == "date"
    assert tools["get_progress"]["parameters"]["properties"]["to"]["format"] == "date"
    assert (
        tools["reschedule_session"]["parameters"]["properties"]["new_datetime"]["format"]
        == "date-time"
    )


# POST /reset must undo all in-memory session mutations, reset sequential action IDs,
# and truncate actions_log.jsonl back to empty so test runs remain deterministic.
def test_reset_restores_state_and_truncates_action_log(
    client: TestClient, log_path: Path
) -> None:
    new_time = "2026-12-28T17:30:00+05:30"
    r1 = call_tool(
        client,
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": new_time},
    )
    assert r1["ok"] is True
    assert r1["data"]["session"]["start"] == new_time

    r2 = call_tool(
        client,
        "escalate_to_coach",
        "P009",
        "parent",
        {"student_id": "ST009", "reason": "mentor_change", "summary": "Test summary"},
    )
    assert r2["ok"] is True
    assert r2["data"]["task"]["task_id"] == "T-0001"

    r3 = call_tool(
        client,
        "log_feedback",
        "ST010",
        "teen",
        {"student_id": "ST010", "text": "Great workshop!"},
    )
    assert r3["ok"] is True
    assert r3["data"]["feedback"]["feedback_id"] == "FB-0001"
    assert len(read_log_entries(log_path)) == 3

    reset_resp = client.post("/reset")
    assert reset_resp.status_code == 200
    assert reset_resp.json() == {"ok": True, "data": {"reset": True}}

    # Log file must be empty and original session time/ID counters must be restored.
    assert read_log_entries(log_path) == []

    sessions_after = call_tool(
        client,
        "list_sessions",
        "P014",
        "parent",
        {"student_id": "ST014", "status": "upcoming"},
    )
    assert sessions_after["ok"] is True
    s005_after = next(
        s for s in sessions_after["data"]["sessions"] if s["session_id"] == "S005"
    )
    assert s005_after["start"] == "2026-12-29T16:30:00+05:30"

    r2_after = call_tool(
        client,
        "escalate_to_coach",
        "P009",
        "parent",
        {"student_id": "ST009", "reason": "mentor_change", "summary": "Test summary"},
    )
    assert r2_after["data"]["task"]["task_id"] == "T-0001"
