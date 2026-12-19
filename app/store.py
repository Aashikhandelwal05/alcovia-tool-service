"""In-memory data store, normalization, reference clock, and action logging."""

from __future__ import annotations

import copy
import json
import re
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any


_ID_PATTERN = re.compile(r"^([A-Z]+?)0*(\d+)$")


def normalize_id(value: str) -> str:
    """Normalize entity/resource IDs by trimming whitespace and uppercasing."""
    return value.strip().upper()


def canonicalize_id(value: str, expected_prefix: str, width: int) -> str:
    """Normalize case/whitespace and zero-padding drift (e.g. 'st12' -> 'ST012')."""
    norm = normalize_id(value)
    match = _ID_PATTERN.match(norm)
    if match and match.group(1) == expected_prefix:
        num = int(match.group(2))
        if num > 0:
            return f"{expected_prefix}{num:0{width}d}"
    return norm


def normalize_name(value: str) -> str:
    """Trim whitespace and collapse internal spacing; fix all-lowercase names."""
    collapsed = " ".join(value.strip().split())
    if collapsed and collapsed == collapsed.lower():
        return collapsed.title()
    return collapsed


def parse_progress_date(raw: str) -> date:
    """Parse progress log dates supporting both YYYY-MM-DD and DD/MM/YYYY."""
    text = raw.strip()
    try:
        return date.fromisoformat(text)
    except ValueError:
        return datetime.strptime(text, "%d/%m/%Y").date()


def parse_iso_datetime(raw: str, default_tz: Any) -> datetime:
    """Parse an ISO datetime string and normalize it to default_tz."""
    dt = datetime.fromisoformat(raw.strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(default_tz)


class DataStore:
    """Holds normalized state loaded from data/, supports reset and JSONL logging."""

    def __init__(self, data_dir: Path, log_path: Path) -> None:
        self.data_dir = Path(data_dir)
        self.log_path = Path(log_path)
        self.lock = threading.RLock()

        self._initial_snapshot = self._load_and_normalize()
        self.reset()

    def _read_json(self, filename: str) -> Any:
        with open(self.data_dir / filename, "r", encoding="utf-8") as f:
            return json.load(f)

    def _load_and_normalize(self) -> dict[str, Any]:
        meta = self._read_json("meta.json")
        now_dt = datetime.fromisoformat(meta["now"])
        tz = now_dt.tzinfo

        students: dict[str, dict[str, Any]] = {}
        for raw in self._read_json("students.json"):
            sid = normalize_id(raw["student_id"])
            students[sid] = {
                "student_id": sid,
                "name": normalize_name(raw["name"]),
                "grade": int(raw["grade"]),
                "coach_id": normalize_id(raw["coach_id"]) if raw.get("coach_id") else None,
                "parent_ids": [normalize_id(pid) for pid in raw.get("parent_ids", [])],
                "status": raw["status"].strip().lower(),
                "joined_on": raw["joined_on"].strip(),
                "phone": raw.get("phone"),
            }

        parents: dict[str, dict[str, Any]] = {}
        for raw in self._read_json("parents.json"):
            pid = normalize_id(raw["parent_id"])
            parents[pid] = {
                "parent_id": pid,
                "name": normalize_name(raw["name"]),
                "student_ids": [normalize_id(sid) for sid in raw.get("student_ids", [])],
                "phone": raw.get("phone"),
                "email": raw.get("email"),
            }

        coaches: dict[str, dict[str, Any]] = {}
        for raw in self._read_json("coaches.json"):
            cid = normalize_id(raw["coach_id"])
            coaches[cid] = {
                "coach_id": cid,
                "name": normalize_name(raw["name"]),
                "email": raw.get("email"),
                "student_ids": [normalize_id(sid) for sid in raw.get("student_ids", [])],
            }

        roadmaps: dict[str, dict[str, Any]] = {}
        for raw in self._read_json("roadmaps.json"):
            sid = normalize_id(raw["student_id"])
            roadmaps[sid] = {
                "student_id": sid,
                "updated_at": raw["updated_at"].strip(),
                "goals": copy.deepcopy(raw["goals"]),
            }

        # Deduplicate sessions by canonical session_id (e.g., S057 appears twice).
        sessions: dict[str, dict[str, Any]] = {}
        for raw in self._read_json("sessions.json"):
            sess_id = normalize_id(raw["session_id"])
            if sess_id in sessions:
                continue
            start_dt = parse_iso_datetime(raw["start"], tz)
            raw_summary = raw.get("summary_for_family")
            summary = raw_summary.strip() if isinstance(raw_summary, str) else None
            if not summary:
                summary = None
            raw_internal = raw.get("internal_note")
            internal_note = raw_internal.strip() if isinstance(raw_internal, str) else None
            if not internal_note:
                internal_note = None

            sessions[sess_id] = {
                "session_id": sess_id,
                "student_id": normalize_id(raw["student_id"]),
                "mentor_id": normalize_id(raw["mentor_id"]),
                "mentor_name": normalize_name(raw["mentor_name"]),
                "type": raw["type"].strip(),
                "start": start_dt.isoformat(),
                "start_dt": start_dt,
                "duration_min": int(raw["duration_min"]),
                "status": raw["status"].strip().lower(),
                "internal_note": internal_note,
                "summary": summary,
            }

        progress_logs: list[dict[str, Any]] = []
        for raw in self._read_json("progress_logs.json"):
            parsed_date = parse_progress_date(raw["date"])
            progress_logs.append(
                {
                    "log_id": normalize_id(raw["log_id"]),
                    "student_id": normalize_id(raw["student_id"]),
                    "date": parsed_date.isoformat(),
                    "date_obj": parsed_date,
                    "text": raw["text"],
                    "logged_by": normalize_id(raw["logged_by"]) if raw.get("logged_by") else None,
                }
            )

        faqs: list[dict[str, Any]] = []
        for raw in self._read_json("faqs.json"):
            faqs.append(
                {
                    "faq_id": normalize_id(raw["faq_id"]),
                    "question": raw["question"].strip(),
                    "answer": raw["answer"].strip(),
                    "category": raw.get("category", "").strip().lower(),
                    "updated_at": raw["updated_at"].strip(),
                    "updated_date": date.fromisoformat(raw["updated_at"].strip()),
                    "audience": raw.get("audience", "all").strip().lower(),
                }
            )

        return {
            "now_dt": now_dt,
            "now_str": meta["now"],
            "tz": tz,
            "students": students,
            "parents": parents,
            "coaches": coaches,
            "roadmaps": roadmaps,
            "sessions": sessions,
            "progress_logs": progress_logs,
            "faqs": faqs,
        }

    def reset(self) -> None:
        """Restore initial dataset in memory and truncate actions_log.jsonl."""
        with self.lock:
            snap = copy.deepcopy(self._initial_snapshot)
            self.now_dt: datetime = snap["now_dt"]
            self.now_str: str = snap["now_str"]
            self.tz = snap["tz"]
            self.students: dict[str, dict[str, Any]] = snap["students"]
            self.parents: dict[str, dict[str, Any]] = snap["parents"]
            self.coaches: dict[str, dict[str, Any]] = snap["coaches"]
            self.roadmaps: dict[str, dict[str, Any]] = snap["roadmaps"]
            self.sessions: dict[str, dict[str, Any]] = snap["sessions"]
            self.progress_logs: list[dict[str, Any]] = snap["progress_logs"]
            self.faqs: list[dict[str, Any]] = snap["faqs"]
            self.task_counter: int = 0
            self.feedback_counter: int = 0
            self.reschedule_counts: dict[tuple[str, int, int], int] = {}
            self.escalate_cache: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
            self.feedback_cache: dict[tuple[str, str, str, str], dict[str, Any]] = {}

            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("", encoding="utf-8")

    def append_action_log(
        self,
        caller_id: str,
        role: str,
        tool: str,
        args: dict[str, Any],
        result: dict[str, Any],
    ) -> None:
        """Append a single successful action record to actions_log.jsonl."""
        entry = {
            "caller_id": caller_id,
            "role": role,
            "tool": tool,
            "args": args,
            "result": result,
            "timestamp": self.now_str,
        }
        with self.lock:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
