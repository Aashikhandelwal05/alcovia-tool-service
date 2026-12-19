"""Auth, student scope checks, and role-based field visibility."""

from __future__ import annotations

from typing import Any

from app.errors import ToolError
from app.store import DataStore, canonicalize_id, normalize_id

VALID_ROLES = frozenset({"teen", "parent", "coach"})

_ACCESS_DENIED_STUDENT_MSG = (
    "Student is not accessible to this caller or does not exist."
)
_AUTH_FAILED_MSG = (
    "Authentication failed: caller_id is unknown or does not match the claimed role."
)


def authenticate_caller(store: DataStore, caller_id: str, role: str) -> str:
    """Verify caller_id exists and belongs to the claimed role.

    Returns normalized caller_id. Never trusts role alone.
    """
    if role not in VALID_ROLES:
        raise ToolError(
            "invalid_request",
            f"Invalid role {role!r}. Must be one of: teen, parent, coach.",
        )

    norm_caller = normalize_id(caller_id)
    if role == "teen":
        exists = norm_caller in store.students
    elif role == "parent":
        exists = norm_caller in store.parents
    else:
        exists = norm_caller in store.coaches

    if not exists:
        raise ToolError("forbidden", _AUTH_FAILED_MSG)

    return norm_caller


def get_authorized_student_ids(
    store: DataStore, caller_id: str, role: str
) -> list[str]:
    """Return sorted student_ids symmetrically linked to the verified caller."""
    norm_caller = authenticate_caller(store, caller_id, role)

    if role == "teen":
        return [norm_caller]

    if role == "parent":
        parent = store.parents[norm_caller]
        # Require symmetric agreement between parents.json and students.json.
        return sorted(
            sid
            for sid in parent["student_ids"]
            if sid in store.students and norm_caller in store.students[sid]["parent_ids"]
        )

    coach = store.coaches[norm_caller]
    # Require symmetric agreement between coaches.json and students.json.
    return sorted(
        sid
        for sid in coach["student_ids"]
        if sid in store.students and store.students[sid]["coach_id"] == norm_caller
    )


def authorize(
    store: DataStore,
    caller_id: str,
    role: str,
    student_id: str | None,
) -> dict[str, Any]:
    """Central check for student-scoped calls.

    Returns the student record or raises ToolError (needs_clarification when
    omitted with multiple students in scope; forbidden for missing/disallowed IDs).
    """
    authorized_ids = get_authorized_student_ids(store, caller_id, role)

    if student_id is None:
        if len(authorized_ids) == 1:
            return store.students[authorized_ids[0]]
        if len(authorized_ids) > 1:
            choices = ", ".join(
                f"{sid} ({store.students[sid]['name']})" for sid in authorized_ids
            )
            raise ToolError(
                "needs_clarification",
                f"Multiple students are accessible for your account ({choices}). "
                "Please specify which student_id you mean.",
            )
        raise ToolError("forbidden", _ACCESS_DENIED_STUDENT_MSG)

    norm_sid = canonicalize_id(student_id, "ST", 3)
    if norm_sid not in authorized_ids:
        raise ToolError("forbidden", _ACCESS_DENIED_STUDENT_MSG)

    return store.students[norm_sid]


def format_student_for_caller(student: dict[str, Any]) -> dict[str, Any]:
    """Project student record to public response fields matching sample_calls.json."""
    return {
        "student_id": student["student_id"],
        "name": student["name"],
        "grade": student["grade"],
        "coach_id": student["coach_id"],
        "status": student["status"],
    }


def format_session_for_caller(
    session: dict[str, Any], role: str, include_internal_for_coach: bool = True
) -> dict[str, Any]:
    """Project session record, hiding internal_note from teen and parent roles."""
    payload: dict[str, Any] = {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": session["summary"],
    }
    if role == "coach" and include_internal_for_coach:
        payload["internal_note"] = session["internal_note"]
    return payload


def is_faq_visible_to_role(faq: dict[str, Any], role: str) -> bool:
    """Restrict internal-audience FAQs exclusively to coach callers."""
    if role == "coach":
        return faq["audience"] in ("all", "internal")
    return faq["audience"] == "all" and faq["category"] != "internal"
