import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
ACTIONS_LOG = ROOT_DIR / "actions_log.jsonl"

# The whole dataset, cleaned, held in memory. Filled by reset().
DB = {}


def read_json(filename):
    with open(DATA_DIR / filename, encoding="utf-8") as file:
        return json.load(file)


def parse_datetime(value, timezone):
    """Parse an ISO datetime that has an offset or Z, and convert it to local time."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("datetime has no timezone")
    return parsed.astimezone(timezone)


def parse_date(value):
    """Parse YYYY-MM-DD or DD/MM/YYYY (both appear in the progress logs)."""
    value = value.strip()
    if "/" in value:
        return datetime.strptime(value, "%d/%m/%Y").date()
    return date.fromisoformat(value)


def clean_id(value):
    return value.strip().upper()


def clean_name(name):
    name = " ".join(name.split())
    # Only re-capitalise all-lowercase names, so "Kiara D'Souza" is left alone.
    if name == name.lower():
        name = name.title()
    return name


def load_students():
    students = {}
    for student in read_json("students.json"):
        student["student_id"] = clean_id(student["student_id"])
        student["name"] = clean_name(student["name"])
        students[student["student_id"]] = student
    return students


def load_sessions(timezone):
    sessions = {}
    for session in read_json("sessions.json"):
        session_id = session["session_id"]
        if session_id in sessions:
            continue  # S057 appears twice with identical contents
        session["student_id"] = clean_id(session["student_id"])
        session["start"] = parse_datetime(session["start"], timezone)
        # An empty or missing summary must come out as null, not "".
        session["summary_for_family"] = session.get("summary_for_family") or None
        sessions[session_id] = session
    return sessions


def load_progress():
    entries = read_json("progress_logs.json")
    for entry in entries:
        entry["student_id"] = clean_id(entry["student_id"])
        entry["date"] = parse_date(entry["date"])
    entries.sort(key=lambda entry: (entry["date"], entry["log_id"]))
    return entries


def load_faqs():
    """Where the same question has several answers, keep only the newest."""
    newest = {}
    for faq in read_json("faqs.json"):
        question = " ".join(faq["question"].lower().split())
        if question not in newest or faq["updated_at"] > newest[question]["updated_at"]:
            newest[question] = faq
    return sorted(newest.values(), key=lambda faq: faq["faq_id"])


def load_by_id(filename, id_key):
    records = {}
    for record in read_json(filename):
        records[clean_id(record[id_key])] = record
    return records


def reset():
    """Rebuild the dataset from data/ and empty the action log and counters."""
    meta = read_json("meta.json")
    timezone = ZoneInfo(meta["timezone"])

    DB.clear()
    DB["timezone"] = timezone
    DB["now"] = parse_datetime(meta["now"], timezone)
    DB["students"] = load_students()
    DB["parents"] = load_by_id("parents.json", "parent_id")
    DB["coaches"] = load_by_id("coaches.json", "coach_id")
    DB["roadmaps"] = load_by_id("roadmaps.json", "student_id")
    DB["sessions"] = load_sessions(timezone)
    DB["progress"] = load_progress()
    DB["faqs"] = load_faqs()
    DB["task_count"] = 0
    DB["feedback_count"] = 0

    ACTIONS_LOG.write_text("", encoding="utf-8")


def log_action(tool, caller_id, role, args, result):
    """Append one successful action to the log, stamped with meta.json time."""
    action = {
        "at": DB["now"].isoformat(),
        "tool": tool,
        "caller_id": caller_id,
        "role": role,
        "args": args,
        "result": result,
    }
    with open(ACTIONS_LOG, "a", encoding="utf-8") as file:
        file.write(json.dumps(action) + "\n")


# State lives in memory, so a restart must also start with an empty log.
reset()
