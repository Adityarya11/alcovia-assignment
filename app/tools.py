import re

from app import policy, store
from app.store import DB

MAX_FAQ_RESULTS = 5

# Words too common to say anything about which FAQ is wanted.
STOPWORDS = set(
    "a an the is are was be do does did how what when where who why which can could will would "
    "should i me my we our you your they their it this that there to of in on for and or if with "
    "about at by from get any have has am please tell know want need s policy".split()
)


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
        raise policy.not_found("This student has no roadmap yet. Tell the user; do not invent one.")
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
        for ending in ("ing", "ed", "s"):
            if word.endswith(ending) and not word.endswith("ss") and len(word) - len(ending) >= 3:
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
        # A weak match is worse than none: at least half the words must be found, and
        # a single word only counts when it is in the question itself.
        if not matched or len(matched) * 2 < len(wanted):
            continue
        if not in_question and len(matched) < 2:
            continue
        scored.append((len(matched) + len(in_question), faq))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["faq_id"]))

    result = []
    for score, faq in scored[:MAX_FAQ_RESULTS]:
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


def schema(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


# name -> {"description": str, "parameters": JSON schema, "function": f(caller_id, role, args)}
TOOLS = {
    "list_students": {
        "description": "List the students the caller can act for.",
        "parameters": schema({"name": string()}),
        "function": list_students,
    },
    "get_roadmap": {
        "description": "Goals and milestones for a student.",
        "parameters": schema({"student_id": string()}, ["student_id"]),
        "function": get_roadmap,
    },
    "list_sessions": {
        "description": "A student's sessions.",
        "parameters": schema(
            {"student_id": string(), "status": string(enum=policy.SESSION_STATUS_FILTERS)},
            ["student_id"],
        ),
        "function": list_sessions,
    },
    "get_progress": {
        "description": "Progress entries for a student.",
        "parameters": schema({"student_id": string(), "from": string(), "to": string()}, ["student_id"]),
        "function": get_progress,
    },
    "search_faqs": {
        "description": "Search programme FAQs.",
        "parameters": schema({"query": string()}, ["query"]),
        "function": search_faqs,
    },
    "reschedule_session": {
        "description": "Move a session to a new time.",
        "parameters": schema(
            {"session_id": string(), "new_datetime": string()}, ["session_id", "new_datetime"]
        ),
        "function": reschedule_session,
    },
    "escalate_to_coach": {
        "description": "Create a task for the student's coach.",
        "parameters": schema(
            {
                "student_id": string(),
                "reason": string(enum=policy.ESCALATION_REASONS),
                "summary": string(maxLength=policy.MAX_SUMMARY_LENGTH),
            },
            ["student_id", "reason", "summary"],
        ),
        "function": escalate_to_coach,
    },
    "log_feedback": {
        "description": "Record feedback or a complaint.",
        "parameters": schema(
            {"student_id": string(), "text": string(maxLength=policy.MAX_FEEDBACK_LENGTH)},
            ["student_id", "text"],
        ),
        "function": log_feedback,
    },
}
