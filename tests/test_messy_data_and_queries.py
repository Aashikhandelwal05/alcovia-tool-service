"""Tests for Step 1 messy-data normalization, date/time boundaries, FAQs, and clarification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import call_tool


# Step 1 messy data: ST011 leading space/lowercase name, duplicate session S057,
# missing roadmap/logs for ST015, paused student ST013, and L010 'st003' casing.
def test_messy_data_normalization_and_incomplete_records(client: TestClient) -> None:
    # ST011 name ' aarav khanna' is normalized and discoverable via 'Aarav'.
    st11 = call_tool(client, "list_students", "P011", "parent", {"name": "Aarav"})
    assert st11["ok"] is True
    assert st11["data"]["students"] == [
        {
            "student_id": "ST011",
            "name": "Aarav Khanna",
            "grade": 11,
            "coach_id": "C02",
            "status": "active",
        }
    ]

    # S057 appears twice in sessions.json; list_sessions must deduplicate it.
    st12_sessions = call_tool(
        client, "list_sessions", "P012", "parent", {"student_id": "ST012"}
    )
    ids = [s["session_id"] for s in st12_sessions["data"]["sessions"]]
    assert ids.count("S057") == 1

    # ST015 has no entry in roadmaps.json -> honest not_found; progress -> empty list.
    st15_roadmap = call_tool(
        client, "get_roadmap", "C03", "coach", {"student_id": "ST015"}
    )
    assert st15_roadmap["ok"] is False
    assert st15_roadmap["error"]["code"] == "not_found"

    st15_progress = call_tool(
        client, "get_progress", "P015", "parent", {"student_id": "ST015"}
    )
    assert st15_progress == {"ok": True, "data": {"entries": []}}

    # Paused student ST013 has 0 upcoming sessions and 3 past completed sessions.
    st13_up = call_tool(
        client,
        "list_sessions",
        "P013",
        "parent",
        {"student_id": "ST013", "status": "upcoming"},
    )
    assert st13_up == {"ok": True, "data": {"sessions": []}}

    # S011 (ST009) had null notes in raw JSON -> summary is null without crashing.
    st09_past = call_tool(
        client,
        "list_sessions",
        "P009",
        "parent",
        {"student_id": "ST009", "status": "past"},
    )
    s011 = next(s for s in st09_past["data"]["sessions"] if s["session_id"] == "S011")
    assert s011["summary"] is None

    # L010 had lowercase 'st003'; must appear in ST003's progress with canonical 'ST003'.
    st03_prog = call_tool(
        client, "get_progress", "ST003", "teen", {"student_id": "ST003"}
    )
    l010 = next(e for e in st03_prog["data"]["entries"] if e["log_id"] == "L010")
    assert l010["student_id"] == "ST003"


# Upcoming vs past classification relative to meta.now (2026-12-21T10:00:00+05:30):
# - S007 (2026-12-21T06:00:00Z = 11:30+05:30) is UPCOMING (+90m after meta.now)
# - S006 (2026-12-15, status='scheduled') is in the PAST -> excluded from upcoming, in past
# - S009 (2026-12-23, status='cancelled') is neither upcoming nor past (only when omitted)
def test_sessions_upcoming_past_timezones_and_exact_boundary(
    client: TestClient, make_custom_client
) -> None:
    # S007 UTC timestamp resolves to 11:30+05:30 (> 10:00+05:30 meta.now).
    st07_up = call_tool(
        client,
        "list_sessions",
        "P008",
        "parent",
        {"student_id": "ST007", "status": "upcoming"},
    )
    assert [s["session_id"] for s in st07_up["data"]["sessions"]] == ["S007", "S040"]
    assert st07_up["data"]["sessions"][0]["start"] == "2026-12-21T11:30:00+05:30"

    # S006 is past-due despite status='scheduled'; must NOT appear in upcoming.
    st02_up = call_tool(
        client,
        "list_sessions",
        "P002",
        "parent",
        {"student_id": "ST002", "status": "upcoming"},
    )
    assert [s["session_id"] for s in st02_up["data"]["sessions"]] == ["S020"]

    st02_past = call_tool(
        client,
        "list_sessions",
        "P002",
        "parent",
        {"student_id": "ST002", "status": "past"},
    )
    assert [s["session_id"] for s in st02_past["data"]["sessions"]] == [
        "S019",
        "S006",
        "S017",
        "S018",
    ]

    # S009 (future cancelled) excluded from upcoming and past; visible when status omitted.
    st04_up = call_tool(
        client,
        "list_sessions",
        "P005",
        "parent",
        {"student_id": "ST004", "status": "upcoming"},
    )
    assert [s["session_id"] for s in st04_up["data"]["sessions"]] == ["S028"]
    st04_past = call_tool(
        client,
        "list_sessions",
        "P005",
        "parent",
        {"student_id": "ST004", "status": "past"},
    )
    assert "S009" not in [s["session_id"] for s in st04_past["data"]["sessions"]]
    st04_all = call_tool(
        client, "list_sessions", "P005", "parent", {"student_id": "ST004"}
    )
    assert "S009" in [s["session_id"] for s in st04_all["data"]["sessions"]]

    # Exact boundary: session starting at meta.now (10:00:00+05:30) is NOT upcoming.
    def set_exact_now_session(data_dir: Path) -> None:
        sessions = json.loads((data_dir / "sessions.json").read_text(encoding="utf-8"))
        sessions[0]["start"] = "2026-12-21T10:00:00+05:30"  # S001 for ST001
        (data_dir / "sessions.json").write_text(json.dumps(sessions), encoding="utf-8")

    boundary_client, _ = make_custom_client(set_exact_now_session)
    b_up = call_tool(
        boundary_client,
        "list_sessions",
        "ST001",
        "teen",
        {"student_id": "ST001", "status": "upcoming"},
    )
    assert [s["session_id"] for s in b_up["data"]["sessions"]] == ["S016"]
    b_past = call_tool(
        boundary_client,
        "list_sessions",
        "ST001",
        "teen",
        {"student_id": "ST001", "status": "past"},
    )
    assert "S001" in [s["session_id"] for s in b_past["data"]["sessions"]]


# get_progress date normalization (DD/MM/YYYY -> YYYY-MM-DD), inclusive bounds,
# single-bound filtering, chronological ordering, and invalid bound errors.
def test_get_progress_date_normalization_and_range_edges(client: TestClient) -> None:
    # ST002 L006 ('17/12/2026') and ST006 L023 ('07/12/2026') and ST011 L042 ('09/11/2026').
    st02_exact = call_tool(
        client,
        "get_progress",
        "P002",
        "parent",
        {"student_id": "ST002", "from": "2026-12-17", "to": "2026-12-17"},
    )
    assert st02_exact["ok"] is True
    assert [(e["log_id"], e["date"]) for e in st02_exact["data"]["entries"]] == [
        ("L006", "2026-12-17")
    ]

    st06_only_from = call_tool(
        client,
        "get_progress",
        "P004",
        "parent",
        {"student_id": "ST006", "from": "2026-11-14"},
    )
    assert [(e["log_id"], e["date"]) for e in st06_only_from["data"]["entries"]] == [
        ("L022", "2026-11-14"),
        ("L023", "2026-12-07"),
    ]

    st11_only_to = call_tool(
        client,
        "get_progress",
        "ST011",
        "teen",
        {"student_id": "ST011", "to": "2026-11-09"},
    )
    assert [(e["log_id"], e["date"]) for e in st11_only_to["data"]["entries"]] == [
        ("L044", "2026-10-28"),
        ("L042", "2026-11-09"),
    ]

    # Invalid bounds: from > to, non-ISO date format, impossible date, timestamp.
    for bad_args in [
        {"student_id": "ST012", "from": "2026-12-20", "to": "2026-11-01"},
        {"student_id": "ST012", "from": "17/12/2026"},
        {"student_id": "ST012", "to": "2026-02-30"},
        {"student_id": "ST012", "from": "2026-11-01T00:00:00"},
        {"student_id": "ST012", "from": ""},
    ]:
        res = call_tool(client, "get_progress", "P012", "parent", bad_args)
        assert res["ok"] is False
        assert res["error"]["code"] == "invalid_request"


# search_faqs must prefer the newest version of contradictory FAQs, surface updated_at,
# and return empty results (never top-1 junk) when no FAQ genuinely matches.
def test_search_faqs_stale_conflicts_and_no_match(client: TestClient) -> None:
    resched = call_tool(
        client,
        "search_faqs",
        "P001",
        "parent",
        {"query": "how do I reschedule a session"},
    )
    assert resched["ok"] is True
    assert [f["faq_id"] for f in resched["data"]["results"]] == ["F017"]
    assert resched["data"]["results"][0]["updated_at"] == "2026-09-01"
    assert "12 hours" in resched["data"]["results"][0]["answer"]

    refund = call_tool(
        client, "search_faqs", "ST001", "teen", {"query": "what is the refund policy"}
    )
    assert refund["ok"] is True
    assert [f["faq_id"] for f in refund["data"]["results"]] == ["F018"]
    assert refund["data"]["results"][0]["updated_at"] == "2026-07-15"

    # Additional representative FAQ topics match the right entry first.
    for query, expected_id in [
        ("data privacy", "F019"),
        ("winter break", "F016"),
        ("sibling discount", "F015"),
        ("upi", "F014"),
        ("whatsapp support hours", "F022"),
    ]:
        r = call_tool(client, "search_faqs", "P001", "parent", {"query": query})
        assert r["ok"] is True
        assert r["data"]["results"][0]["faq_id"] == expected_id

    # Unrelated or unanswerable queries must return empty results, never nearest junk.
    for query in [
        "quantum physics tutoring",
        "does Alcovia teach Python",
        "how much does Alcovia cost",
        "what is the",
        "coach retention discount",  # teen must not get F015 sibling discount as fallback
    ]:
        res = call_tool(client, "search_faqs", "ST001", "teen", {"query": query})
        assert res == {"ok": True, "data": {"results": []}}


# needs_clarification must trigger when caller has multiple students or upcoming
# sessions in scope and omits the disambiguating ID (never guessing).
def test_needs_clarification_on_ambiguous_scope(client: TestClient) -> None:
    # P004 has 2 children (ST005, ST006); omitting student_id -> needs_clarification.
    for tool, extra in [
        ("get_roadmap", {}),
        ("list_sessions", {}),
        ("get_progress", {}),
        ("escalate_to_coach", {"reason": "other", "summary": "Needs follow-up"}),
        ("log_feedback", {"text": "Great session"}),
    ]:
        r = call_tool(client, tool, "P004", "parent", extra)
        assert r["ok"] is False
        assert r["error"]["code"] == "needs_clarification"
        assert "ST005" in r["error"]["message"] and "ST006" in r["error"]["message"]

    # Coach omitting student_id also receives needs_clarification.
    r_coach = call_tool(client, "get_roadmap", "C01", "coach", {})
    assert r_coach["ok"] is False
    assert r_coach["error"]["code"] == "needs_clarification"

    # ST001 has 2 upcoming sessions (S001, S016); omitting session_id -> needs_clarification.
    r_resched = call_tool(
        client,
        "reschedule_session",
        "ST001",
        "teen",
        {"new_datetime": "2026-12-30T17:00:00+05:30"},
    )
    assert r_resched["ok"] is False
    assert r_resched["error"]["code"] == "needs_clarification"
    assert "S001" in r_resched["error"]["message"] and "S016" in r_resched["error"]["message"]

    # Single-student caller omitting student_id resolves unambiguously.
    r_single = call_tool(client, "get_roadmap", "P001", "parent", {})
    assert r_single["ok"] is True
    assert r_single["data"]["student_id"] == "ST001"
