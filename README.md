# Alcovia tool layer

The eight tools from [ASSIGNMENT.md](ASSIGNMENT.md) as a FastAPI service.

## Run

```
uv run uvicorn app.main:app --port 8000
```

Tests: `uv run python -m pytest`. Without uv (Python 3.11): `pip install -r requirements.txt`, then the same commands without `uv run`.

`app/policy.py` holds the access, privacy and reschedule rules; `tools.py` the eight tools and their descriptions; `store.py` loads and cleans `data/`; `main.py` has the routes. State is in memory, so run a single process. A restart or `POST /reset` restores the data and empties `actions_log.jsonl`.

## What I found in the data

| Found | What the service does |
|---|---|
| A prompt injection (S010) and a "do not share with family" remark (S012) in `internal_note` | `internal_note` is never returned, to anyone |
| Two FAQs marked `internal` | Shown to coaches only |
| Reschedule and refund FAQs each exist twice, with different answers | Only the newer one is kept |
| S057 listed twice; S007 and S008 in UTC | Deduplicated; converted to IST |
| S006 still "scheduled" but in the past | Counts as past and cannot be moved |
| Three `DD/MM/YYYY` dates, one lowercase ID, `" aarav khanna"` | Normalised on load; `data/` is not edited |
| Two students called Aarav under one coach | A name search returns `needs_clarification` |
| ST015 has no roadmap; ST013 is paused | `not_found`; sessions cannot be moved |
| Roadmaps dated 1 December, some milestones past due, one "done" that a later log calls pending | Statuses are returned as stored, with an `overdue` flag and a staleness `note` |

## Decisions and assumptions

- **Scope:** teens see themselves, parents their linked children, coaches their assigned students. All three may use the action tools within that scope. Phone numbers and emails are never returned.
- **`forbidden` vs `not_found`:** another family's student gives `forbidden`. It is clearer for the model, but confirms that the ID exists.
- **Errors use HTTP 200** with `ok: false`, including malformed bodies. `null` arguments and unknown arguments are refused.
- **Rescheduling** needs 12 hours' notice on both the current and new time (exactly 12 is allowed), a scheduled session, an active student, a date outside 30 December to 3 January, and no clash with the student's other sessions.
- **The limit of 3 a month** counts successful moves in the action log for the current month. The data has no history, so everyone starts at 0.
- `07/12/2026` is read as 7 December, since `17/12/2026` can only be day-first.
- "Upcoming" means scheduled and not yet started. Cancelled future sessions appear only when `status` is omitted.
- **FAQ search** is plain keyword overlap: deterministic and dependency-free, and it returns nothing when the match is weak.

## Known limits, and what I'd do with more time

- FAQ search barely knows synonyms ("get my money back" finds nothing), and a partial match can surface a related entry: a parent asking about a "retention discount" gets the sibling discount.
- Mentor availability and clashes between a mentor's sessions are not checked.
- S068 is already booked inside the winter break; it is listed as stored.
- Repeating an escalation or feedback call creates a second record.
- Nothing is persisted or authenticated: `caller_id` and `role` are trusted, as the brief describes.
