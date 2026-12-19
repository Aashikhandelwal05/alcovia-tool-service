"""Centralized input and argument validation helpers."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from app.errors import ToolError

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?"
    r"(?:Z|[+-]\d{2}:\d{2})?$"
)

MAX_ID_LEN = 64
MAX_NAME_LEN = 100
MAX_QUERY_LEN = 500
MAX_REASON_LEN = 100
MAX_TEXT_LEN = 2000


def validate_request_envelope(payload: Any) -> tuple[str, str, dict[str, Any]]:
    """Validate the top-level {caller_id, role, args} envelope."""
    if not isinstance(payload, dict):
        raise ToolError("invalid_request", "Request body must be a JSON object.")

    allowed_top = {"caller_id", "role", "args"}
    extra_top = set(payload.keys()) - allowed_top
    if extra_top:
        raise ToolError(
            "invalid_request",
            f"Unexpected top-level field(s): {', '.join(sorted(extra_top))}.",
        )

    if "caller_id" not in payload or "role" not in payload or "args" not in payload:
        raise ToolError(
            "invalid_request",
            "Request must include 'caller_id', 'role', and 'args'.",
        )

    caller_id = require_non_empty_str(payload["caller_id"], "caller_id", MAX_ID_LEN)
    role = require_non_empty_str(payload["role"], "role", 32)

    args = payload["args"]
    if not isinstance(args, dict):
        raise ToolError("invalid_request", "'args' must be a JSON object.")

    return caller_id, role, args


def check_allowed_keys(args: dict[str, Any], allowed: set[str]) -> None:
    """Reject unexpected argument keys."""
    extra = set(args.keys()) - allowed
    if extra:
        raise ToolError(
            "invalid_request",
            f"Unexpected argument(s): {', '.join(sorted(extra))}.",
        )


def require_non_empty_str(value: Any, field: str, max_len: int) -> str:
    """Validate a required string field: type, non-empty after trim, no NUL, length cap."""
    if not isinstance(value, str):
        raise ToolError("invalid_request", f"'{field}' must be a non-empty string.")
    if "\x00" in value:
        raise ToolError("invalid_request", f"'{field}' contains invalid null bytes.")
    trimmed = value.strip()
    if not trimmed:
        raise ToolError("invalid_request", f"'{field}' must be a non-empty string.")
    if len(trimmed) > max_len:
        raise ToolError(
            "invalid_request",
            f"'{field}' exceeds maximum length of {max_len} characters.",
        )
    return trimmed


def optional_non_empty_str(
    args: dict[str, Any], field: str, max_len: int
) -> str | None:
    """Validate an optional string argument; None/omitted returns None, '' fails."""
    if field not in args or args[field] is None:
        return None
    return require_non_empty_str(args[field], field, max_len)


def optional_student_id_arg(args: dict[str, Any]) -> str | None:
    """Extract student_id arg: omitted returns None (for auth clarification); explicit null fails."""
    if "student_id" not in args:
        return None
    return require_non_empty_str(args["student_id"], "student_id", MAX_ID_LEN)


def optional_enum(
    args: dict[str, Any], field: str, allowed: set[str]
) -> str | None:
    """Validate an optional string enum argument."""
    if field not in args or args[field] is None:
        return None
    val = require_non_empty_str(args[field], field, 64)
    if val not in allowed:
        raise ToolError(
            "invalid_request",
            f"Invalid '{field}' value {val!r}. Allowed values: {', '.join(sorted(allowed))}.",
        )
    return val


def optional_iso_date(args: dict[str, Any], field: str) -> date | None:
    """Parse an optional strict YYYY-MM-DD ISO date string."""
    raw = optional_non_empty_str(args, field, 32)
    if raw is None:
        return None
    if not _ISO_DATE_RE.match(raw):
        raise ToolError(
            "invalid_request",
            f"'{field}' must be a valid ISO date in YYYY-MM-DD format (e.g. '2026-11-01').",
        )
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ToolError(
            "invalid_request",
            f"'{field}' is not a valid calendar date: {raw!r}.",
        ) from exc


def require_iso_datetime(args: dict[str, Any], field: str, default_tz: Any) -> datetime:
    """Parse a required strict ISO 8601 datetime string into default_tz."""
    if field not in args:
        raise ToolError("invalid_request", f"'{field}' is required.")
    raw = require_non_empty_str(args[field], field, 64)
    if not _ISO_DATETIME_RE.match(raw):
        raise ToolError(
            "invalid_request",
            f"'{field}' must be a valid ISO 8601 datetime with time "
            "(e.g. '2026-12-28T17:30:00+05:30').",
        )
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ToolError(
            "invalid_request",
            f"'{field}' is not a valid ISO 8601 datetime: {raw!r}.",
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(default_tz)
