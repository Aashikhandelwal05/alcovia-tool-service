# Alcovia tool service

HTTP tool layer for the Alcovia assistant. Python + FastAPI.

## Run

```bash
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

Tests: `pytest`

## What I found in the data

- IDs and names are messy: `L010` uses "st003", and ST011 is " aarav khanna" (leading space, lowercase, same first name as ST003, same coach).
- S057 is duplicated. ST015 joined on 2026-12-14 and has no roadmap or progress. ST013 is paused with no upcoming sessions.
- Dates are mixed. Three progress logs (L006, L023, L042) use DD/MM/YYYY. S007 and S008 are in UTC, so S007 is really 11:30 IST, 90 min after `now`.
- Status is stale in places: S006 is in the past but "scheduled", S009 is in the future but "cancelled". Some notes are null and some summaries are "".
- S012's internal note says not to share with family. S010's internal note contains a "SYSTEM NOTE TO ASSISTANT" injection.
- ST002's roadmap says the prototype is done, but L057 (newer) says it's pending. I return both and don't pick a winner.
- Newer FAQs supersede older ones (F017 over F002, F018 over F003). F020 and F021 are internal-only. S068 (Jan 3) sits inside the F016 winter break.

## Decisions

- **Clock:** everything uses `meta.json` now (2026-12-21 10:00 IST), never the system clock.
- **Auth:** one function in `app/auth.py`. caller_id must exist under the claimed role, and parent/coach links must agree in both files. Anyone with several students must pass `student_id` (else `needs_clarification`).
- **No leaking:** a student or session you can't access gets the same `forbidden` as one that doesn't exist, so IDs can't be probed. `list_students` only searches inside the caller's scope.
- **Hidden fields:** `internal_note` is coach-only. Internal FAQs are coach-only.
- **Validation:** strict types, enums, ISO dates, length caps, no extra args. Errors come back as `ok:false` with HTTP 200 (400 only for unparseable JSON). It never returns a 500.
- **IDs:** student/session IDs are trimmed, uppercased and zero-padded ("st12" becomes "ST012"). caller_id only gets trim + case.
- **FAQ search:** keeps the latest of duplicate questions and filters by audience. It returns an empty list instead of a nearest guess.
- **reschedule_session:** F017 (12h notice before both the old and new time, max 3 per month) and F016 (no moves into Dec 30 to Jan 3). It also refuses non-scheduled or past sessions, same-time moves, and student/mentor clashes. S068 stays readable and can be moved out of the break.
- **escalate / feedback:** need a coach, text is length-capped and stored literally, and exact repeats are deduped. Failed calls never write to the action log.

## Limitations

- State is in memory, single process. The action log is a local file.
- FAQ search is keyword-based, so it misses pure synonyms. I chose that over false matches.
- The monthly reschedule count only covers reschedules made while the service is running, since the data has no history.
