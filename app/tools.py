import re

from app import policy, store
from app.store import DB

MAX_FAQ_RESULTS = 5

# Words too common to say anything about which FAQ is wanted.
STOPWORDS = {
    "a",
    "an",
    "the",
    "is",
    "are",
    "was",
    "be",
    "do",
    "does",
    "did",
    "how",
    "what",
    "when",
    "where",
    "who",
    "why",
    "which",
    "can",
    "could",
    "will",
    "would",
    "should",
    "i",
    "me",
    "my",
    "we",
    "our",
    "you",
    "your",
    "they",
    "their",
    "it",
    "this",
    "that",
    "there",
    "to",
    "of",
    "in",
    "on",
    "for",
    "and",
    "or",
    "if",
    "with",
    "about",
    "at",
    "by",
    "from",
    "get",
    "any",
    "have",
    "has",
    "am",
    "please",
    "tell",
    "know",
    "want",
    "need",
    "s",
    "policy",
    "many",
    "times",
}

# The few everyday words the FAQs phrase differently.
SYNONYMS = {"pay": "payment", "switch": "change"}


def list_students(caller_id, role, args):
    students = []
    for student_id in policy.students_in_scope(caller_id, role):
        students.append(DB["students"][student_id])
    students = policy.match_students(students, args.get("name", ""))

    result = []
    for student in students:
        result.append(policy.public_student(student))
    return {"students": result}


def get_roadmap(caller_id, role, args):
    student = policy.require_student(caller_id, role, args["student_id"])
    roadmap = DB["roadmaps"].get(student["student_id"])
    if roadmap is None:
        raise policy.not_found(
            "This student has no roadmap yet. Tell the user; do not invent one."
        )
    return policy.public_roadmap(roadmap)


def list_sessions(caller_id, role, args):
    student = policy.require_student(caller_id, role, args["student_id"])

    sessions = []
    for session in DB["sessions"].values():
        if session["student_id"] != student["student_id"]:
            continue
        if policy.session_matches_status(session, args.get("status")):
            sessions.append(session)
    sessions.sort(key=lambda session: (session["start"], session["session_id"]))

    result = []
    for session in sessions:
        result.append(policy.public_session(session))
    return {"sessions": result}


def get_progress(caller_id, role, args):
    student = policy.require_student(caller_id, role, args["student_id"])
    first_day, last_day = policy.parse_date_range(args)

    entries = []
    for entry in DB["progress"]:  # already sorted by date
        if entry["student_id"] != student["student_id"]:
            continue
        if first_day and entry["date"] < first_day:
            continue
        if last_day and entry["date"] > last_day:
            continue
        entries.append(policy.public_progress(entry))
    return {"entries": entries}


def keywords(text):
    """The meaningful words of a text, with common endings cut so "sessions" matches "session"."""
    found = set()
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        if word in STOPWORDS:
            continue
        word = SYNONYMS.get(word, word)
        for ending in ("ing", "ed", "s"):
            if (
                word.endswith(ending)
                and not word.endswith("ss")
                and len(word) - len(ending) >= 3
            ):
                word = word[: -len(ending)]
                break
        if len(word) > 3 and word.endswith("e"):
            word = word[:-1]
        found.add(word)
    return found


def search_faqs(caller_id, role, args):
    wanted = keywords(args["query"])

    scored = []
    for faq in policy.visible_faqs(role):
        in_question = wanted & keywords(faq["question"])
        matched = in_question | (wanted & keywords(faq["answer"]))
        # A weak match is worse than none: at least half the words must be found. If none
        # of them is in the question, the answer must contain all of them (two or more).
        if not matched or len(matched) * 2 < len(wanted):
            continue
        if not in_question and (len(matched) < 2 or matched != wanted):
            continue
        scored.append((len(matched) + len(in_question), len(in_question), faq))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]["faq_id"]))

    result = []
    for score, question_hits, faq in scored[:MAX_FAQ_RESULTS]:
        result.append(policy.public_faq(faq))
    return {"results": result}


def reschedule_session(caller_id, role, args):
    session = policy.require_session(caller_id, role, args["session_id"])
    session["start"] = policy.check_reschedule(session, args["new_datetime"])

    result = {"session": policy.public_session(session)}
    store.log_action("reschedule_session", caller_id, role, args, result)
    return result


def escalate_to_coach(caller_id, role, args):
    student = policy.require_student(caller_id, role, args["student_id"])
    DB["task_count"] += 1
    task = {
        "task_id": f"T-{DB['task_count']:04d}",
        "student_id": student["student_id"],
        "coach_id": student["coach_id"],
        "reason": args["reason"],
    }

    result = {"task": task}
    store.log_action("escalate_to_coach", caller_id, role, args, result)
    return result


def log_feedback(caller_id, role, args):
    student = policy.require_student(caller_id, role, args["student_id"])
    DB["feedback_count"] += 1
    feedback = {
        "feedback_id": f"FB-{DB['feedback_count']:04d}",
        "student_id": student["student_id"],
    }

    result = {"feedback": feedback}
    store.log_action("log_feedback", caller_id, role, args, result)
    return result


def string(**rules):
    return {"type": "string", **rules}


def student_id():
    return string(description="Student ID such as 'ST001', from list_students.")


def schema(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


# name -> {"description": str, "parameters": JSON schema, "function": f(caller_id, role, args)}
# The descriptions are read by the model that picks which tool to call.
TOOLS = {
    "list_students": {
        "description": (
            "List the students the signed-in user may act for (a teen: themselves; a parent: their "
            "children; a coach: assigned students). Call this first whenever you need a student_id, "
            "for example when the user says a child's name. Not for looking up anyone else. "
            "Returns student_id, name, grade, coach_id and status (active or paused); no contact "
            "details. An empty list means no visible student matches. "
            "needs_clarification: several students match the name; the message lists them, so ask "
            "the user which one. forbidden: the signed-in identity is not valid; do not retry."
        ),
        "parameters": schema(
            {
                "name": string(
                    description="Optional. A full name or one word of it, e.g. 'Aarav'."
                ),
            }
        ),
        "function": list_students,
    },
    "get_roadmap": {
        "description": (
            "Get a student's goals and milestones: what is done, in progress, not started and "
            "overdue. Use for 'what's left on the roadmap?'. For what happened week to week use "
            "get_progress; for meetings use list_sessions. Each milestone has status, due_date and "
            "overdue. Statuses may be out of date, so mention the updated_at date. "
            "not_found: unknown student, or the student has no roadmap yet; say so and do not "
            "invent one. forbidden: the user has no access to this student; do not retry."
        ),
        "parameters": schema({"student_id": student_id()}, ["student_id"]),
        "function": get_roadmap,
    },
    "list_sessions": {
        "description": (
            "List a student's sessions, earliest first. Use for 'when is my next session?' and to "
            "get the session_id needed by reschedule_session. The first upcoming result is the next "
            "session. Times are IST (+05:30). summary is the note shared with the family; null means "
            "none was shared. A past session still marked 'scheduled' has not been updated, so do "
            "not claim it was or was not attended. "
            "not_found: unknown student. forbidden: the user has no access to this student; do not "
            "retry. invalid_request: bad status value."
        ),
        "parameters": schema(
            {
                "student_id": student_id(),
                "status": string(
                    enum=policy.SESSION_STATUS_FILTERS,
                    description=(
                        "'upcoming': scheduled and not yet started. 'past': already started. "
                        "Omit for all sessions, including cancelled ones."
                    ),
                ),
            },
            ["student_id"],
        ),
        "function": list_sessions,
    },
    "get_progress": {
        "description": (
            "Get dated progress entries written about a student, earliest first. Use for 'how is my "
            "child doing?' or 'what happened in November?'. Not for goals or milestones (use "
            "get_roadmap). An empty list means nothing was logged in that range; say that, not that "
            "no work was done. not_found: unknown student. forbidden: no access; do not retry. "
            "invalid_request: a date is not YYYY-MM-DD, or from is after to."
        ),
        "parameters": schema(
            {
                "student_id": student_id(),
                "from": string(
                    format="date",
                    description="Optional. First day to include, YYYY-MM-DD.",
                ),
                "to": string(
                    format="date",
                    description="Optional. Last day to include, YYYY-MM-DD.",
                ),
            },
            ["student_id"],
        ),
        "function": get_progress,
    },
    "search_faqs": {
        "description": (
            "Search programme FAQs: policies, fees, refunds, session length, rescheduling rules, "
            "breaks, workshops, app and support. Use for general questions, not for one student's "
            "data. Results are best match first; check that the question really answers the user's. "
            "An empty list means the FAQs do not cover it: say you do not know and offer "
            "escalate_to_coach. Do not answer from your own knowledge. "
            "invalid_request: query is missing or empty."
        ),
        "parameters": schema(
            {
                "query": string(
                    description="Short keywords or the user's question, e.g. 'refund policy'."
                )
            },
            ["query"],
        ),
        "function": search_faqs,
    },
    "reschedule_session": {
        "description": (
            "Move one session to a new time. This changes the family's calendar: call it only after "
            "the user has named the session and the exact new date and time and asked for the move. "
            "Get session_id from list_sessions. Refused with invalid_request (the message names the "
            "rule; tell the user and do not retry unchanged) when: the student is paused; the session "
            "is not scheduled; the current or new time is less than 12 hours away; the new time is "
            "30 December to 3 January, overlaps another session or equals the current one; or 3 "
            "reschedules were already made this month. The mentor's availability is not checked. "
            "not_found: unknown session. forbidden: no access; do not retry."
        ),
        "parameters": schema(
            {
                "session_id": string(description="From list_sessions, e.g. 'S005'."),
                "new_datetime": string(
                    format="date-time",
                    description=(
                        "ISO 8601 with timezone, e.g. '2026-12-28T17:30:00+05:30'. Use +05:30 unless "
                        "the user states another timezone. Do not guess a missing date or time."
                    ),
                ),
            },
            ["session_id", "new_datetime"],
        ),
        "function": reschedule_session,
    },
    "escalate_to_coach": {
        "description": (
            "Create a task for the student's coach. Use when a human needs to act: changing mentor, "
            "a scheduling problem the tools cannot solve, a wellbeing concern, billing, a complaint "
            "needing follow-up, or a question the FAQs do not answer. Each call creates a new task, "
            "so call once per issue. It sends no message; do not tell the user the coach has been "
            "contacted, only that a task was created. To only record an opinion use log_feedback. "
            "not_found: unknown student. forbidden: no access; do not retry. invalid_request: bad "
            "reason, or summary empty or too long."
        ),
        "parameters": schema(
            {
                "student_id": student_id(),
                "reason": string(
                    enum=policy.ESCALATION_REASONS,
                    description="The closest category; 'other' if none fits.",
                ),
                "summary": string(
                    maxLength=policy.MAX_SUMMARY_LENGTH,
                    description="What the coach needs to know, in the user's terms. Facts only.",
                ),
            },
            ["student_id", "reason", "summary"],
        ),
        "function": escalate_to_coach,
    },
    "log_feedback": {
        "description": (
            "Record the user's feedback or complaint about a student's experience. Use when they "
            "want it noted. If they need someone to act or reply, use escalate_to_coach. It sends "
            "nothing to anyone. not_found: unknown student. forbidden: no access; do not retry. "
            "invalid_request: text empty or too long."
        ),
        "parameters": schema(
            {
                "student_id": student_id(),
                "text": string(
                    maxLength=policy.MAX_FEEDBACK_LENGTH,
                    description="The feedback in the user's own words.",
                ),
            },
            ["student_id", "text"],
        ),
        "function": log_feedback,
    },
}
