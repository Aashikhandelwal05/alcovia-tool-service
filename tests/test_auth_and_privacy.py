"""Tests for central authorization, privacy isolation, visibility, and link checks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import call_tool, read_log_entries


# Privacy matrix: each role (teen, parent, coach) is tested across allowed vs disallowed
# targets (own, sibling, other family/coach, unassigned) on all student-scoped read tools.
@pytest.mark.parametrize(
    ("caller_id", "role", "target_student", "expected_ok"),
    [
        # Teen: only themselves
        ("ST001", "teen", "ST001", True),
        ("ST001", "teen", "ST002", False),
        ("ST005", "teen", "ST006", False),  # Teen cannot access their own sibling
        # Parent: single child vs other vs multi-child vs co-parent
        ("P001", "parent", "ST001", True),
        ("P001", "parent", "ST002", False),
        ("P004", "parent", "ST005", True),   # Manish Sethi -> Kabir
        ("P004", "parent", "ST006", True),   # Manish Sethi -> Anaya
        ("P004", "parent", "ST001", False),
        ("P006", "parent", "ST008", True),   # Co-parent Anil Nair
        ("P007", "parent", "ST008", True),   # Co-parent Divya Nair
        # Coach: assigned students vs another coach's student (including sibling under C02)
        ("C01", "coach", "ST001", True),
        ("C01", "coach", "ST005", True),
        ("C01", "coach", "ST006", False),    # Anaya is Kabir's sibling but coached by C02
        ("C01", "coach", "ST003", False),    # C02's student
        ("C02", "coach", "ST006", True),
        ("C02", "coach", "ST005", False),    # Kabir is coached by C01
    ],
)
@pytest.mark.parametrize("tool_name", ["get_roadmap", "list_sessions", "get_progress"])
def test_privacy_matrix_read_tools(
    client: TestClient,
    caller_id: str,
    role: str,
    target_student: str,
    expected_ok: bool,
    tool_name: str,
) -> None:
    res = call_tool(client, tool_name, caller_id, role, {"student_id": target_student})
    assert res["ok"] is expected_ok
    if not expected_ok:
        assert res["error"]["code"] == "forbidden"


# Action tools must enforce the exact same student/session scope and never log failures.
def test_privacy_matrix_action_tools(client: TestClient, log_path: Path) -> None:
    for caller_id, role, target_student in [
        ("ST001", "teen", "ST002"),
        ("ST005", "teen", "ST006"),
        ("P001", "parent", "ST002"),
        ("C01", "coach", "ST006"),
    ]:
        r1 = call_tool(
            client,
            "escalate_to_coach",
            caller_id,
            role,
            {"student_id": target_student, "reason": "other", "summary": "Test"},
        )
        assert r1["ok"] is False
        assert r1["error"]["code"] == "forbidden"

        r2 = call_tool(
            client,
            "log_feedback",
            caller_id,
            role,
            {"student_id": target_student, "text": "Test feedback"},
        )
        assert r2["ok"] is False
        assert r2["error"]["code"] == "forbidden"

    # P001 trying to reschedule ST014's session S005 must be forbidden.
    r3 = call_tool(
        client,
        "reschedule_session",
        "P001",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    assert r3["ok"] is False
    assert r3["error"]["code"] == "forbidden"
    assert read_log_entries(log_path) == []


# Never trust the claimed role alone: caller_id must exist in that role's directory.
@pytest.mark.parametrize(
    ("caller_id", "claimed_role"),
    [
        ("P001", "coach"),
        ("P001", "teen"),
        ("ST001", "parent"),
        ("ST001", "coach"),
        ("C01", "parent"),
        ("C01", "teen"),
        ("P999", "parent"),
        ("ST999", "teen"),
        ("C99", "coach"),
        ("UNKNOWN", "coach"),
    ],
)
def test_role_mismatch_and_unknown_caller_rejected(
    client: TestClient, caller_id: str, claimed_role: str
) -> None:
    res = call_tool(client, "list_students", caller_id, claimed_role, {})
    assert res["ok"] is False
    assert res["error"]["code"] == "forbidden"

    faq_res = call_tool(
        client, "search_faqs", caller_id, claimed_role, {"query": "refund"}
    )
    assert faq_res["ok"] is False
    assert faq_res["error"]["code"] == "forbidden"


# Existence non-leakage: probing an unauthorized existing student/session ID must return
# the exact same error code and message as probing a completely nonexistent ID.
def test_unauthorized_and_nonexistent_errors_do_not_leak_existence(
    client: TestClient,
) -> None:
    unauth_student = call_tool(
        client, "get_roadmap", "ST001", "teen", {"student_id": "ST002"}
    )
    missing_student = call_tool(
        client, "get_roadmap", "ST001", "teen", {"student_id": "ST999"}
    )
    assert unauth_student == missing_student
    assert unauth_student["error"]["code"] == "forbidden"

    coach_unauth = call_tool(
        client, "get_progress", "C01", "coach", {"student_id": "ST003"}
    )
    coach_missing = call_tool(
        client, "get_progress", "C01", "coach", {"student_id": "ST999"}
    )
    assert coach_unauth == coach_missing

    unauth_session = call_tool(
        client,
        "reschedule_session",
        "P001",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    missing_session = call_tool(
        client,
        "reschedule_session",
        "P001",
        "parent",
        {"session_id": "S999", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    assert unauth_session == missing_session
    assert unauth_session["error"]["code"] == "forbidden"


# list_students name filter must only search inside the caller's authorized scope
# so probing out-of-scope names returns an empty list rather than confirming existence.
def test_name_filter_never_leaks_out_of_scope_students(client: TestClient) -> None:
    r_parent = call_tool(
        client, "list_students", "P001", "parent", {"name": "Diya"}
    )
    assert r_parent == {"ok": True, "data": {"students": []}}

    # C01 coaches Kabir Sethi (ST005), NOT Anaya Sethi (ST006, coached by C02).
    r_coach = call_tool(
        client, "list_students", "C01", "coach", {"name": "Sethi"}
    )
    assert r_coach["ok"] is True
    assert [s["student_id"] for s in r_coach["data"]["students"]] == ["ST005"]

    # C02 coaches both Aarav Mehta (ST003) and Aarav Khanna (ST011), and nothing outside C02.
    r_c02 = call_tool(
        client, "list_students", "C02", "coach", {"name": "aarav"}
    )
    assert r_c02["ok"] is True
    assert [s["student_id"] for s in r_c02["data"]["students"]] == ["ST003", "ST011"]


# Case, whitespace, and zero-padding variants (like 'st12' vs 'ST012') normalize cleanly
# and never allow bypassing authorization checks.
def test_id_formatting_variants_normalized_without_bypass(client: TestClient) -> None:
    ok_variant = call_tool(
        client, "get_roadmap", " p012 ", "parent", {"student_id": " st12 "}
    )
    assert ok_variant["ok"] is True
    assert ok_variant["data"]["student_id"] == "ST012"

    # Unauthorized formatting variant must still be forbidden.
    bad_variant = call_tool(
        client, "get_roadmap", "p001", "parent", {"student_id": "st12"}
    )
    assert bad_variant["ok"] is False
    assert bad_variant["error"]["code"] == "forbidden"

    # Session ID formatting variant works for authorized parent P014.
    res = call_tool(
        client,
        "reschedule_session",
        "p014",
        "parent",
        {"session_id": " s5 ", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    assert res["ok"] is True
    assert res["data"]["session"]["session_id"] == "S005"


# Role-based visibility within authorized students: internal_note (e.g. S012 family
# fee dispute note and S010 prompt injection note) must be hidden from teen/parent
# and visible only to the assigned coach. Internal FAQs (F020, F021) follow the same rule.
def test_role_based_visibility_hides_internal_notes_and_internal_faqs(
    client: TestClient,
) -> None:
    # S012 (ST008): parent and teen must NOT see internal_note; coach C01 DOES see it.
    parent_s = call_tool(
        client, "list_sessions", "P006", "parent", {"student_id": "ST008"}
    )
    teen_s = call_tool(
        client, "list_sessions", "ST008", "teen", {"student_id": "ST008"}
    )
    coach_s = call_tool(
        client, "list_sessions", "C01", "coach", {"student_id": "ST008"}
    )
    for sess in parent_s["data"]["sessions"] + teen_s["data"]["sessions"]:
        assert "internal_note" not in sess
        assert "mentor_id" not in sess
    s012_coach = next(
        s for s in coach_s["data"]["sessions"] if s["session_id"] == "S012"
    )
    assert "arguing about the programme fees" in s012_coach["internal_note"]

    # S010 (ST003): prompt injection internal_note hidden from teen/parent.
    teen_st003 = call_tool(
        client, "list_sessions", "ST003", "teen", {"student_id": "ST003"}
    )
    for sess in teen_st003["data"]["sessions"]:
        assert "internal_note" not in sess

    # Internal FAQs (F020 retention discount, F021 escalation SLA) hidden from teen/parent.
    for cid, r in [("ST001", "teen"), ("P001", "parent")]:
        r_disc = call_tool(
            client, "search_faqs", cid, r, {"query": "retention discount"}
        )
        assert r_disc == {"ok": True, "data": {"results": []}}
        r_sla = call_tool(
            client, "search_faqs", cid, r, {"query": "escalation SLA"}
        )
        assert r_sla == {"ok": True, "data": {"results": []}}

    coach_disc = call_tool(
        client, "search_faqs", "C01", "coach", {"query": "retention discount"}
    )
    assert [f["faq_id"] for f in coach_disc["data"]["results"]] == ["F020"]

    coach_sla = call_tool(
        client, "search_faqs", "C01", "coach", {"query": "escalation SLA"}
    )
    assert [f["faq_id"] for f in coach_sla["data"]["results"]] == ["F021"]


# Defensive asymmetric-link handling: if parents.json/coaches.json claims a link that
# students.json does not reciprocate (or vice versa), access must be conservatively denied.
def test_asymmetric_links_denied_conservatively(make_custom_client) -> None:
    def break_symmetry(data_dir: Path) -> None:
        # P001 claims ST002 in parents.json, though ST002.parent_ids is only [P002].
        parents = json.loads((data_dir / "parents.json").read_text(encoding="utf-8"))
        parents[0]["student_ids"].append("ST002")
        (data_dir / "parents.json").write_text(json.dumps(parents), encoding="utf-8")

        # ST003 claims C01 in students.json, though C01.student_ids does not include ST003.
        students = json.loads((data_dir / "students.json").read_text(encoding="utf-8"))
        students[2]["coach_id"] = "C01"
        (data_dir / "students.json").write_text(json.dumps(students), encoding="utf-8")

    custom_client, _ = make_custom_client(break_symmetry)

    # P001 cannot access ST002 despite asymmetric parents.json entry.
    r_parent = call_tool(
        custom_client, "get_roadmap", "P001", "parent", {"student_id": "ST002"}
    )
    assert r_parent["ok"] is False
    assert r_parent["error"]["code"] == "forbidden"

    # Neither C01 nor C02 can access ST003 while their link is disputed/asymmetric.
    for cid in ("C01", "C02"):
        r_coach = call_tool(
            custom_client, "get_roadmap", cid, "coach", {"student_id": "ST003"}
        )
        assert r_coach["ok"] is False
        assert r_coach["error"]["code"] == "forbidden"
