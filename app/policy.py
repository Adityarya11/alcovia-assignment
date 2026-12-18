import json
from datetime import date, timedelta

from app import store
from app.store import DB

MIN_NOTICE = timedelta(hours=12)  # F017
MAX_RESCHEDULES_PER_MONTH = 3  # F017
SESSION_STATUS_FILTERS = ["upcoming", "past"]
ESCALATION_REASONS = [
    "mentor_change",
    "schedule_issue",
    "wellbeing",
    "billing",
    "complaint",
    "other",
]
MAX_SUMMARY_LENGTH = 1000
MAX_FEEDBACK_LENGTH = 2000


class ToolError(Exception):
    """A refusal that is sent back to the model as {"ok": false, "error": ...}."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def forbidden(message):
    return ToolError("forbidden", message)


def not_found(message):
    return ToolError("not_found", message)


def invalid_request(message):
    return ToolError("invalid_request", message)


# ---- Identity and scope ----


def identify(caller_id, role):
    """Check that the caller exists in the given role, and return the clean caller ID."""
    if not isinstance(caller_id, str) or not isinstance(role, str):
        raise invalid_request("caller_id and role are required and must be strings.")

    if role == "teen":
        known = DB["students"]
    elif role == "parent":
        known = DB["parents"]
    elif role == "coach":
        known = DB["coaches"]
    else:
        raise invalid_request("role must be teen, parent or coach.")

    caller_id = store.clean_id(caller_id)
    if caller_id not in known:
        raise forbidden("This caller is not registered with that role.")
    return caller_id


def students_in_scope(caller_id, role):
    """The IDs of the students this caller may see and act for."""
    if role == "teen":
        return [caller_id]
    if role == "parent":
        return sorted(DB["parents"][caller_id]["student_ids"])
    return sorted(DB["coaches"][caller_id]["student_ids"])


def require_student(caller_id, role, student_id):
    """Return the student, or refuse if unknown or outside the caller's scope."""
    student_id = store.clean_id(student_id)
    if student_id not in DB["students"]:
        raise not_found("No student with that ID. Use list_students to get valid IDs.")
    if student_id not in students_in_scope(caller_id, role):
        raise forbidden("This caller has no access to that student. Do not retry.")
    return DB["students"][student_id]


def require_session(caller_id, role, session_id):
    """Return the session, or refuse if unknown or outside the caller's scope."""
    session_id = store.clean_id(session_id)
    if session_id not in DB["sessions"]:
        raise not_found("No session with that ID. Use list_sessions to get valid IDs.")
    session = DB["sessions"][session_id]
    if session["student_id"] not in students_in_scope(caller_id, role):
        raise forbidden("This caller has no access to that session. Do not retry.")
    return session


def match_students(students, name):
    """Filter by full name or one word of it. Two or more matches must be clarified."""
    wanted = " ".join(name.split()).lower()
    if not wanted:
        return students

    matches = []
    for student in students:
        full_name = student["name"].lower()
        if wanted == full_name or wanted in full_name.split():
            matches.append(student)

    if len(matches) > 1:
        candidates = []
        for student in matches:
            candidates.append(f"{student['student_id']} {student['name']}")
        raise ToolError(
            "needs_clarification",
            f"Several students match: {', '.join(candidates)}. Ask the user which one they mean.",
        )
    return matches


# ---- Arguments ----


def check_args(args, schema):
    """Check args against a tool's JSON schema (all our arguments are strings)."""
    if not isinstance(args, dict):
        raise invalid_request("args must be a JSON object.")

    properties = schema["properties"]
    required = schema.get("required", [])

    for name in args:
        if name not in properties:
            allowed = ", ".join(properties) or "none"
            raise invalid_request(f"Unknown argument {name!r}. Allowed: {allowed}.")

    for name in required:
        if name not in args:
            raise invalid_request(f"Missing required argument '{name}'.")

    for name, value in args.items():
        rules = properties[name]
        if not isinstance(value, str):
            raise invalid_request(f"Argument '{name}' must be a string.")
        if name in required and not value.strip():
            raise invalid_request(f"Argument '{name}' must not be empty.")
        if "enum" in rules and value not in rules["enum"]:
            choices = ", ".join(rules["enum"])
            raise invalid_request(f"Argument '{name}' must be one of: {choices}.")
        if "maxLength" in rules and len(value) > rules["maxLength"]:
            raise invalid_request(
                f"Argument '{name}' is longer than {rules['maxLength']} characters."
            )


def parse_date_range(args):
    """Read the optional "from" and "to" arguments as strict YYYY-MM-DD dates."""
    dates = {"from": None, "to": None}
    for name in dates:
        if name not in args:
            continue
        try:
            parsed = date.fromisoformat(args[name])
        except ValueError:
            parsed = None
        # fromisoformat also accepts forms like 20261101, so compare the round trip.
        if parsed is None or parsed.isoformat() != args[name]:
            raise invalid_request(f"Argument '{name}' must be a date as YYYY-MM-DD.")
        dates[name] = parsed

    if dates["from"] and dates["to"] and dates["from"] > dates["to"]:
        raise invalid_request("'from' must not be after 'to'.")
    return dates["from"], dates["to"]


def session_matches_status(session, status):
    """Upcoming means scheduled and not started yet. Past means already started, whatever the status."""
    if status == "upcoming":
        return session["status"] == "scheduled" and session["start"] > DB["now"]
    if status == "past":
        return session["start"] <= DB["now"]
    return True


# ---- Privacy: the only fields that may leave the service ----


def public_student(student):
    return {
        "student_id": student["student_id"],
        "name": student["name"],
        "grade": student["grade"],
        "coach_id": student["coach_id"],
        "status": student["status"],
    }


def public_session(session):
    # internal_note is deliberately absent: nobody gets it, coaches included.
    return {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"].isoformat(),
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": session["summary_for_family"],
    }


def public_roadmap(roadmap):
    goals = []
    for goal in roadmap["goals"]:
        milestones = []
        for milestone in goal["milestones"]:
            due = date.fromisoformat(milestone["due_date"])
            milestones.append(
                {
                    "milestone_id": milestone["milestone_id"],
                    "title": milestone["title"],
                    "status": milestone["status"],
                    "due_date": milestone["due_date"],
                    "overdue": milestone["status"] != "done" and due < DB["now"].date(),
                }
            )
        goals.append(
            {
                "goal_id": goal["goal_id"],
                "title": goal["title"],
                "milestones": milestones,
            }
        )

    return {
        "student_id": roadmap["student_id"],
        "updated_at": roadmap["updated_at"],
        "goals": goals,
        "note": f"Roadmap last updated on {roadmap['updated_at']}; statuses may be out of date.",
    }


def public_progress(entry):
    return {
        "log_id": entry["log_id"],
        "student_id": entry["student_id"],
        "date": entry["date"].isoformat(),
        "text": entry["text"],
    }


def public_faq(faq):
    return {
        "faq_id": faq["faq_id"],
        "question": faq["question"],
        "answer": faq["answer"],
        "updated_at": faq["updated_at"],
    }


def visible_faqs(role):
    visible = []
    for faq in DB["faqs"]:
        if faq["audience"] == "internal" and role != "coach":
            continue
        visible.append(faq)
    return visible


# ---- Rescheduling ----


def count_reschedules(student_id):
    """Successful reschedules for this student this month, read from the action log."""
    this_month = DB["now"].strftime("%Y-%m")
    count = 0
    with open(store.ACTIONS_LOG, encoding="utf-8") as file:
        for line in file:
            action = json.loads(line)
            if action["tool"] != "reschedule_session":
                continue
            if not action["at"].startswith(this_month):
                continue
            if action["result"]["session"]["student_id"] == student_id:
                count += 1
    return count


def in_winter_break(moment):
    """30 December to 3 January inclusive (F016)."""
    if moment.month == 12:
        return moment.day >= 30
    if moment.month == 1:
        return moment.day <= 3
    return False


def overlaps_another_session(session, new_start):
    new_end = new_start + timedelta(minutes=session["duration_min"])
    for other in DB["sessions"].values():
        if other["session_id"] == session["session_id"]:
            continue
        if other["student_id"] != session["student_id"]:
            continue
        if other["status"] != "scheduled":
            continue
        other_end = other["start"] + timedelta(minutes=other["duration_min"])
        if new_start < other_end and other["start"] < new_end:
            return True
    return False


def check_reschedule(session, new_datetime):
    """Apply every reschedule rule, and return the new start time if all of them pass."""
    student = DB["students"][session["student_id"]]
    earliest_allowed = DB["now"] + MIN_NOTICE

    if student["status"] == "paused":
        raise invalid_request(
            "The programme is paused for this student, so sessions cannot be moved."
        )
    if session["status"] != "scheduled":
        raise invalid_request(
            f"This session is {session['status']}. Only scheduled sessions can be moved."
        )
    if session["start"] < earliest_allowed:
        raise invalid_request(
            "Sessions need 12 hours' notice. This one has passed or starts too soon."
        )

    try:
        new_start = store.parse_datetime(new_datetime, DB["timezone"])
    except (ValueError, OverflowError):
        raise invalid_request(
            "new_datetime must be ISO 8601 with a timezone, e.g. 2026-12-28T17:30:00+05:30."
        )

    if new_start < earliest_allowed:
        raise invalid_request("The new time must be at least 12 hours from now.")
    if in_winter_break(new_start):
        raise invalid_request(
            "No sessions run during the winter break, 30 December to 3 January."
        )
    if new_start == session["start"]:
        raise invalid_request("The session is already at that time.")
    if overlaps_another_session(session, new_start):
        raise invalid_request("That time overlaps another session of this student.")
    if count_reschedules(session["student_id"]) >= MAX_RESCHEDULES_PER_MONTH:
        raise invalid_request("This student has used all 3 reschedules for this month.")

    return new_start
