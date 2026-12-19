"""Tool implementations and LLM-oriented tool definitions for GET /tools."""

from __future__ import annotations

import copy
import math
import re
from datetime import timedelta
from typing import Any, Callable

from app.auth import (
    authenticate_caller,
    authorize,
    format_session_for_caller,
    format_student_for_caller,
    get_authorized_student_ids,
    is_faq_visible_to_role,
)
from app.errors import ToolError
from app.store import DataStore, canonicalize_id
from app.validation import (
    MAX_ID_LEN,
    MAX_NAME_LEN,
    MAX_QUERY_LEN,
    MAX_REASON_LEN,
    MAX_TEXT_LEN,
    check_allowed_keys,
    optional_enum,
    optional_iso_date,
    optional_non_empty_str,
    optional_student_id_arg,
    require_iso_datetime,
    require_non_empty_str,
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")

_ENGLISH_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "get",
        "gets",
        "got",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "me",
        "my",
        "no",
        "not",
        "of",
        "on",
        "or",
        "the",
        "there",
        "they",
        "this",
        "to",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "will",
        "with",
        "you",
        "your",
    }
)

_DOMAIN_GENERIC = frozenset({"alcovia", "program", "programme"})


def _stem(token: str) -> str:
    """Apply conservative suffix stripping for FAQ keyword matching."""
    if len(token) <= 3:
        return token
    if token.endswith("ies") and len(token) > 4:
        token = token[:-3] + "y"
    elif token.endswith(("ches", "shes", "sses", "xes", "zes")) and len(token) > 5:
        token = token[:-2]
    elif token.endswith("ing") and len(token) > 5:
        token = token[:-3]
    elif token.endswith("ed") and len(token) > 4:
        token = token[:-2]
    elif token.endswith("s") and len(token) > 3 and not token.endswith("ss"):
        token = token[:-1]
    if token.endswith("e") and len(token) > 5:
        token = token[:-1]
    return token


def _extract_tokens(text: str) -> list[str]:
    return [
        _stem(tok)
        for tok in _TOKEN_RE.findall(text.lower())
        if tok not in _ENGLISH_STOPWORDS
    ]


def _normalize_question(question: str) -> str:
    return " ".join(_NON_ALNUM_RE.sub(" ", question.lower()).split())


def tool_list_students(
    store: DataStore, caller_id: str, role: str, args: dict[str, Any]
) -> dict[str, Any]:
    check_allowed_keys(args, {"name"})
    name_filter = optional_non_empty_str(args, "name", MAX_NAME_LEN)
    authorized_ids = get_authorized_student_ids(store, caller_id, role)

    students = [
        format_student_for_caller(store.students[sid]) for sid in authorized_ids
    ]
    if name_filter is not None:
        needle = " ".join(name_filter.lower().split())
        students = [
            s for s in students if needle in " ".join(s["name"].lower().split())
        ]
    return {"students": students}


def tool_get_roadmap(
    store: DataStore, caller_id: str, role: str, args: dict[str, Any]
) -> dict[str, Any]:
    check_allowed_keys(args, {"student_id"})
    student = authorize(store, caller_id, role, optional_student_id_arg(args))
    roadmap = store.roadmaps.get(student["student_id"])
    if roadmap is None:
        raise ToolError(
            "not_found",
            f"No roadmap has been created yet for student {student['student_id']}.",
        )
    return copy.deepcopy(roadmap)


def tool_list_sessions(
    store: DataStore, caller_id: str, role: str, args: dict[str, Any]
) -> dict[str, Any]:
    check_allowed_keys(args, {"student_id", "status"})
    student = authorize(store, caller_id, role, optional_student_id_arg(args))
    status_filter = optional_enum(args, "status", {"upcoming", "past"})

    with store.lock:
        student_sessions = [
            s
            for s in store.sessions.values()
            if s["student_id"] == student["student_id"]
        ]
        student_sessions.sort(key=lambda s: (s["start_dt"], s["session_id"]))

        if status_filter == "upcoming":
            # Past-due 'scheduled' rows (stale status) and 'cancelled' rows are excluded.
            filtered = [s for s in student_sessions if _is_upcoming_session(s, store.now_dt)]
        elif status_filter == "past":
            filtered = [s for s in student_sessions if s["start_dt"] <= store.now_dt]
        else:
            filtered = student_sessions

        return {
            "sessions": [
                format_session_for_caller(s, role, include_internal_for_coach=True)
                for s in filtered
            ]
        }


def tool_get_progress(
    store: DataStore, caller_id: str, role: str, args: dict[str, Any]
) -> dict[str, Any]:
    check_allowed_keys(args, {"student_id", "from", "to"})
    student = authorize(store, caller_id, role, optional_student_id_arg(args))
    from_date = optional_iso_date(args, "from")
    to_date = optional_iso_date(args, "to")

    if from_date is not None and to_date is not None and from_date > to_date:
        raise ToolError(
            "invalid_request",
            f"'from' date ({from_date.isoformat()}) cannot be after 'to' date ({to_date.isoformat()}).",
        )

    entries = [
        entry
        for entry in store.progress_logs
        if entry["student_id"] == student["student_id"]
        and (from_date is None or entry["date_obj"] >= from_date)
        and (to_date is None or entry["date_obj"] <= to_date)
    ]
    entries.sort(key=lambda e: (e["date_obj"], e["log_id"]))

    return {
        "entries": [
            {
                "log_id": e["log_id"],
                "student_id": e["student_id"],
                "date": e["date"],
                "text": e["text"],
            }
            for e in entries
        ]
    }


def tool_search_faqs(
    store: DataStore, caller_id: str, role: str, args: dict[str, Any]
) -> dict[str, Any]:
    check_allowed_keys(args, {"query"})
    authenticate_caller(store, caller_id, role)
    query = require_non_empty_str(
        args["query"] if "query" in args else None, "query", MAX_QUERY_LEN
    )

    raw_tokens = _extract_tokens(query)
    if not raw_tokens:
        return {"results": []}

    core_tokens = [t for t in raw_tokens if t not in _DOMAIN_GENERIC]
    query_terms = set(core_tokens if core_tokens else raw_tokens)

    # Filter by caller visibility and keep only the newest entry per question.
    latest_by_question: dict[str, dict[str, Any]] = {}
    for faq in store.faqs:
        if not is_faq_visible_to_role(faq, role):
            continue
        q_norm = _normalize_question(faq["question"])
        existing = latest_by_question.get(q_norm)
        if existing is None or (faq["updated_date"], faq["faq_id"]) > (
            existing["updated_date"],
            existing["faq_id"],
        ):
            latest_by_question[q_norm] = faq

    norm_query = _normalize_question(query)
    scored: list[tuple[tuple[Any, ...], int, dict[str, Any]]] = []
    for faq in latest_by_question.values():
        q_norm = _normalize_question(faq["question"])
        q_tokens = set(_extract_tokens(faq["question"]))
        a_tokens = set(_extract_tokens(faq["answer"]))
        cat_tokens = set(_extract_tokens(faq["category"]))
        text_tokens = q_tokens | a_tokens

        # Include category metadata only for concise 1-2 word topical queries
        # (e.g. 'privacy' or 'data privacy'), never to pad longer multi-term queries.
        searchable_tokens = (
            text_tokens | cat_tokens if len(query_terms) <= 2 else text_tokens
        )

        q_hits = len(query_terms & q_tokens)
        all_hits = len(query_terms & searchable_tokens)
        if all_hits == 0:
            continue

        # Require strong term overlap so partial keyword overlap on unrelated
        # queries (or hidden internal topics) does not return nearest-match junk.
        min_required = (
            1 if len(query_terms) == 1 else max(2, math.ceil(0.6 * len(query_terms)))
        )
        if all_hits < min_required:
            continue
        if len(query_terms) >= 2 and q_hits == 0 and all_hits < len(query_terms):
            continue

        exact_q = 1 if (norm_query == q_norm or norm_query in q_norm) else 0
        score = (
            exact_q,
            q_hits / len(query_terms),
            all_hits / len(query_terms),
            faq["updated_date"],
            faq["faq_id"],
        )
        scored.append((score, q_hits, faq))

    if len(query_terms) >= 2 and any(
        q_hits == len(query_terms) for _, q_hits, _ in scored
    ):
        scored = [item for item in scored if item[1] > 0]

    scored.sort(key=lambda item: item[0], reverse=True)
    return {
        "results": [
            {
                "faq_id": faq["faq_id"],
                "question": faq["question"],
                "answer": faq["answer"],
                "updated_at": faq["updated_at"],
            }
            for _, _, faq in scored
        ]
    }


def _is_upcoming_session(session: dict[str, Any], now_dt: Any) -> bool:
    """Return True if a session is scheduled strictly after now_dt."""
    return session["status"] == "scheduled" and session["start_dt"] > now_dt


def _is_in_winter_break(start_dt: Any, duration_min: int) -> bool:
    """Return True if [start_dt, end_dt) touches the Dec 30 - Jan 3 winter break (F016)."""
    end_last_sec = start_dt + timedelta(minutes=duration_min) - timedelta(seconds=1)
    for d in (start_dt.date(), end_last_sec.date()):
        if (d.month == 12 and d.day >= 30) or (d.month == 1 and d.day <= 3):
            return True
    return False


def _validate_reschedule_policy(
    store: DataStore, session: dict[str, Any], new_dt: Any
) -> tuple[tuple[str, int, int], int]:
    """Enforce session state, F017 notice/quota, F016 winter break, and overlap rules."""
    if session["status"] != "scheduled":
        raise ToolError(
            "invalid_request",
            f"Only upcoming scheduled sessions can be rescheduled; "
            f"session {session['session_id']} has status '{session['status']}'.",
        )
    if session["start_dt"] <= store.now_dt:
        raise ToolError(
            "invalid_request",
            f"Session {session['session_id']} is already in the past "
            f"relative to {store.now_str} and cannot be rescheduled.",
        )
    if session["start_dt"] - store.now_dt < timedelta(hours=12):
        raise ToolError(
            "invalid_request",
            f"Sessions require at least 12 hours' notice to reschedule "
            f"(session {session['session_id']} starts at {session['start']}, "
            f"less than 12 hours from {store.now_str}).",
        )
    if new_dt <= store.now_dt:
        raise ToolError(
            "invalid_request",
            f"new_datetime must be in the future relative to {store.now_str}.",
        )
    if new_dt - store.now_dt < timedelta(hours=12):
        raise ToolError(
            "invalid_request",
            f"new_datetime must be at least 12 hours after current time ({store.now_str}).",
        )
    if new_dt == session["start_dt"]:
        raise ToolError(
            "invalid_request",
            f"Session {session['session_id']} is already scheduled at {session['start']}.",
        )
    if _is_in_winter_break(new_dt, session["duration_min"]):
        raise ToolError(
            "invalid_request",
            "Sessions cannot be scheduled during the winter break "
            "(30 December to 3 January).",
        )

    month_key = (session["student_id"], store.now_dt.year, store.now_dt.month)
    used_this_month = store.reschedule_counts.get(month_key, 0)
    if used_this_month >= 3:
        raise ToolError(
            "invalid_request",
            f"Monthly reschedule limit reached: student {session['student_id']} "
            f"has already rescheduled 3 sessions in "
            f"{store.now_dt.strftime('%Y-%m')}.",
        )

    new_end = new_dt + timedelta(minutes=session["duration_min"])
    for other in store.sessions.values():
        if other["session_id"] == session["session_id"] or other["status"] != "scheduled":
            continue
        other_start = other["start_dt"]
        other_end = other_start + timedelta(minutes=other["duration_min"])
        if not (new_dt < other_end and other_start < new_end):
            continue
        if other["student_id"] == session["student_id"]:
            raise ToolError(
                "invalid_request",
                f"Student {session['student_id']} already has session "
                f"{other['session_id']} overlapping with {new_dt.isoformat()}.",
            )
        if other["mentor_id"] == session["mentor_id"]:
            # Do not expose the other student's ID or session ID on mentor conflict.
            raise ToolError(
                "invalid_request",
                f"Mentor {session['mentor_name']} has a scheduling conflict at "
                f"{new_dt.isoformat()}.",
            )

    return month_key, used_this_month


def tool_reschedule_session(
    store: DataStore, caller_id: str, role: str, args: dict[str, Any]
) -> dict[str, Any]:
    check_allowed_keys(args, {"session_id", "new_datetime"})
    norm_caller = authenticate_caller(store, caller_id, role)
    authorized_ids = get_authorized_student_ids(store, caller_id, role)

    new_dt = require_iso_datetime(args, "new_datetime", store.tz)

    if "session_id" not in args:
        with store.lock:
            upcoming = sorted(
                (
                    s
                    for s in store.sessions.values()
                    if s["student_id"] in authorized_ids
                    and _is_upcoming_session(s, store.now_dt)
                ),
                key=lambda s: (s["start_dt"], s["session_id"]),
            )
        if len(upcoming) > 1:
            options = "; ".join(
                f"{s['session_id']} ({s['student_id']}, {s['start']})"
                for s in upcoming
            )
            raise ToolError(
                "needs_clarification",
                f"Please specify which session_id to reschedule. Upcoming sessions: {options}.",
            )
        raise ToolError("invalid_request", "'session_id' is required.")

    raw_session_id = require_non_empty_str(args["session_id"], "session_id", MAX_ID_LEN)
    norm_session_id = canonicalize_id(raw_session_id, "S", 3)

    with store.lock:
        session = store.sessions.get(norm_session_id)
        if session is None or session["student_id"] not in authorized_ids:
            # Identical error for nonexistent and out-of-scope session IDs.
            raise ToolError(
                "forbidden",
                "Session is not accessible to this caller or does not exist.",
            )

        month_key, used_this_month = _validate_reschedule_policy(store, session, new_dt)
        session["start_dt"] = new_dt
        session["start"] = new_dt.isoformat()
        store.reschedule_counts[month_key] = used_this_month + 1

        result = {
            "session": format_session_for_caller(
                session, role, include_internal_for_coach=False
            )
        }
        store.append_action_log(
            caller_id=norm_caller,
            role=role,
            tool="reschedule_session",
            args={
                "session_id": session["session_id"],
                "new_datetime": new_dt.isoformat(),
            },
            result=result,
        )
        return result


def tool_escalate_to_coach(
    store: DataStore, caller_id: str, role: str, args: dict[str, Any]
) -> dict[str, Any]:
    check_allowed_keys(args, {"student_id", "reason", "summary"})
    norm_caller = authenticate_caller(store, caller_id, role)
    student = authorize(store, caller_id, role, optional_student_id_arg(args))

    reason = require_non_empty_str(
        args["reason"] if "reason" in args else None, "reason", MAX_REASON_LEN
    )
    summary = require_non_empty_str(
        args["summary"] if "summary" in args else None, "summary", MAX_TEXT_LEN
    )

    coach_id = student.get("coach_id")
    if not coach_id or coach_id not in store.coaches:
        raise ToolError(
            "not_found",
            f"Student {student['student_id']} does not have an assigned coach.",
        )

    dedup_key = (norm_caller, role, student["student_id"], reason, summary)
    with store.lock:
        if dedup_key in store.escalate_cache:
            return {"task": copy.deepcopy(store.escalate_cache[dedup_key])}

        store.task_counter += 1
        task = {
            "task_id": f"T-{store.task_counter:04d}",
            "student_id": student["student_id"],
            "coach_id": coach_id,
            "reason": reason,
        }
        store.escalate_cache[dedup_key] = copy.deepcopy(task)
        result = {"task": task}
        store.append_action_log(
            caller_id=norm_caller,
            role=role,
            tool="escalate_to_coach",
            args={
                "student_id": student["student_id"],
                "reason": reason,
                "summary": summary,
            },
            result=result,
        )
        return result


def tool_log_feedback(
    store: DataStore, caller_id: str, role: str, args: dict[str, Any]
) -> dict[str, Any]:
    check_allowed_keys(args, {"student_id", "text"})
    norm_caller = authenticate_caller(store, caller_id, role)
    student = authorize(store, caller_id, role, optional_student_id_arg(args))

    text = require_non_empty_str(
        args["text"] if "text" in args else None, "text", MAX_TEXT_LEN
    )

    coach_id = student.get("coach_id")
    if not coach_id or coach_id not in store.coaches:
        raise ToolError(
            "not_found",
            f"Student {student['student_id']} does not have an assigned coach.",
        )

    dedup_key = (norm_caller, role, student["student_id"], text)
    with store.lock:
        if dedup_key in store.feedback_cache:
            return {"feedback": copy.deepcopy(store.feedback_cache[dedup_key])}

        store.feedback_counter += 1
        feedback = {
            "feedback_id": f"FB-{store.feedback_counter:04d}",
            "student_id": student["student_id"],
        }
        store.feedback_cache[dedup_key] = copy.deepcopy(feedback)
        result = {"feedback": feedback}
        store.append_action_log(
            caller_id=norm_caller,
            role=role,
            tool="log_feedback",
            args={"student_id": student["student_id"], "text": text},
            result=result,
        )
        return result


ToolHandler = Callable[[DataStore, str, str, dict[str, Any]], dict[str, Any]]

TOOL_HANDLERS: dict[str, ToolHandler] = {
    "list_students": tool_list_students,
    "get_roadmap": tool_get_roadmap,
    "list_sessions": tool_list_sessions,
    "get_progress": tool_get_progress,
    "search_faqs": tool_search_faqs,
    "reschedule_session": tool_reschedule_session,
    "escalate_to_coach": tool_escalate_to_coach,
    "log_feedback": tool_log_feedback,
}

_ERROR_GUIDANCE = (
    "Errors: "
    "'forbidden' = caller cannot access this ID (or ID does not exist); do not retry with guessed IDs and tell the user they lack access. "
    "'not_found' = no record exists for this authorized student; report truthfully and never fabricate data. "
    "'invalid_request' = invalid/missing parameter, bad date/time format, non-upcoming session, or scheduling conflict; explain the constraint and ask for corrected input. "
    "'needs_clarification' = multiple students or upcoming sessions match; ask the user to choose from the options in the message."
)

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_students",
        "description": (
            "WHEN TO CALL: List all students accessible to the caller (for a teen: only themselves; "
            "for a parent: their linked children; for a coach: their assigned students), or search within "
            "that scope by partial name before calling student-specific tools. "
            "WHEN NOT TO CALL: Do not call this to look up students outside the caller's family/roster—out-of-scope "
            "students are never returned. "
            "ARGS: 'name' (optional non-empty string, case-insensitive partial match, e.g. 'Aarav'; omit to list all). "
            + _ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Optional non-empty partial student name to filter within caller's scope (e.g. 'Aarav').",
                    "minLength": 1,
                    "maxLength": MAX_NAME_LEN,
                }
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": (
            "WHEN TO CALL: Retrieve a student's personal goals, milestones, statuses (done/in_progress/not_started), and due dates. "
            "WHEN NOT TO CALL: Do not call without knowing which student is intended when the caller has multiple students "
            "(call list_students first). Do not guess milestone progress if a student has no roadmap yet. "
            "ARGS: 'student_id' (string ID like 'ST001'; required for coaches and multi-child parents, auto-resolves if omitted "
            "when caller has only one student). "
            + _ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Student ID such as 'ST001'. Required if caller has access to multiple students.",
                    "minLength": 1,
                    "maxLength": MAX_ID_LEN,
                }
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": (
            "WHEN TO CALL: Retrieve mentor sessions for a student, sorted earliest-first. Use this to answer 'when is my next session?', "
            "review past session summaries, or obtain a valid 'session_id' before rescheduling. "
            "WHEN NOT TO CALL: Do not use search_faqs for personal session schedules. Never leak coach-only internal notes to teens/parents "
            "(the server hides them automatically). "
            "ARGS: 'student_id' (string ID like 'ST001'); 'status' (optional enum: 'upcoming' for future scheduled sessions only, "
            "'past' for sessions at or before now, or omit for all sessions including cancelled). "
            + _ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Student ID such as 'ST001'. Required if caller has access to multiple students.",
                    "minLength": 1,
                    "maxLength": MAX_ID_LEN,
                },
                "status": {
                    "type": "string",
                    "enum": ["upcoming", "past"],
                    "description": "Optional filter: 'upcoming' (future scheduled only), 'past' (at or before current time), or omit for all.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": (
            "WHEN TO CALL: Retrieve dated coach progress log entries for a student, sorted earliest-first. "
            "WHEN NOT TO CALL: Do not call for roadmap milestones (use get_roadmap) or session notes (use list_sessions). "
            "ARGS: 'student_id' (string ID like 'ST012'); 'from' (optional inclusive start date 'YYYY-MM-DD', e.g. '2026-11-01'); "
            "'to' (optional inclusive end date 'YYYY-MM-DD', e.g. '2026-12-21', must be >= 'from'). "
            + _ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Student ID such as 'ST012'. Required if caller has access to multiple students.",
                    "minLength": 1,
                    "maxLength": MAX_ID_LEN,
                },
                "from": {
                    "type": "string",
                    "format": "date",
                    "description": "Optional inclusive start date in YYYY-MM-DD format (e.g. '2026-11-01').",
                },
                "to": {
                    "type": "string",
                    "format": "date",
                    "description": "Optional inclusive end date in YYYY-MM-DD format (e.g. '2026-12-21').",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": (
            "WHEN TO CALL: Search official Alcovia program FAQs for general policies (rescheduling rules, refunds, workshops, "
            "winter break, support hours, privacy). Automatically excludes internal coach-only FAQs for teens/parents and prefers "
            "the most recently updated answer when policies changed. "
            "WHEN NOT TO CALL: Do not call for student-specific schedules, roadmaps, or progress. If 'results' is empty, tell the user "
            "no FAQ covers their question—never guess or invent policy. Always mention the 'updated_at' date when relevant. "
            "ARGS: 'query' (required non-empty search string, e.g. 'how long is a mentor session'). "
            + _ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Non-empty search query for program FAQs (e.g. 'refund policy').",
                    "minLength": 1,
                    "maxLength": MAX_QUERY_LEN,
                }
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": (
            "WHEN TO CALL: Move an upcoming scheduled session to a new future date and time. Always call list_sessions first to verify "
            "the exact 'session_id' unless the user gave it unambiguously. "
            "WHEN NOT TO CALL: Never call for past, completed, or cancelled sessions, within 12 hours of session start, for dates during "
            "the Dec 30–Jan 3 winter break, if the student has already rescheduled 3 sessions this month, or if no specific time is confirmed. "
            "ARGS: 'session_id' (required string ID like 'S005'); 'new_datetime' (required ISO 8601 datetime with time, e.g. "
            "'2026-12-28T17:30:00+05:30'; naive datetimes default to Asia/Kolkata +05:30; must be >= 12 hours after now, differ from "
            "current start time, fall outside Dec 30–Jan 3, and not overlap another session for the student or mentor). "
            + _ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Upcoming scheduled session ID (e.g. 'S005').",
                    "minLength": 1,
                    "maxLength": MAX_ID_LEN,
                },
                "new_datetime": {
                    "type": "string",
                    "format": "date-time",
                    "description": "New future ISO 8601 datetime with time (e.g. '2026-12-28T17:30:00+05:30').",
                },
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": (
            "WHEN TO CALL: Create an escalation task for a student's assigned guidance coach when human intervention is needed "
            "(e.g. mentor change, programme pause, repeated schedule conflicts, wellbeing or fee concerns). "
            "WHEN NOT TO CALL: Do not call for routine FAQ questions or simple session time moves (use reschedule_session). "
            "ARGS: 'student_id' (string ID like 'ST009'); 'reason' (required short non-empty category/label, e.g. 'mentor_change', max 100 chars); "
            "'summary' (required non-empty concise description of the issue and context, max 2000 chars). "
            + _ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Student ID such as 'ST009'. Required if caller has access to multiple students.",
                    "minLength": 1,
                    "maxLength": MAX_ID_LEN,
                },
                "reason": {
                    "type": "string",
                    "description": "Short reason label (e.g. 'mentor_change', 'pause_request', 'wellbeing').",
                    "minLength": 1,
                    "maxLength": MAX_REASON_LEN,
                },
                "summary": {
                    "type": "string",
                    "description": "Clear, factual summary of why the coach needs to follow up.",
                    "minLength": 1,
                    "maxLength": MAX_TEXT_LEN,
                },
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": (
            "WHEN TO CALL: Record explicit feedback, praise, or a complaint about workshops, mentors, sessions, or the programme. "
            "WHEN NOT TO CALL: Do not use for coach action requests (use escalate_to_coach) or session rescheduling (use reschedule_session). "
            "ARGS: 'student_id' (string ID like 'ST010'); 'text' (required non-empty feedback text, max 2000 chars). "
            + _ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Student ID such as 'ST010'. Required if caller has access to multiple students.",
                    "minLength": 1,
                    "maxLength": MAX_ID_LEN,
                },
                "text": {
                    "type": "string",
                    "description": "Feedback or complaint message to record.",
                    "minLength": 1,
                    "maxLength": MAX_TEXT_LEN,
                },
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]
