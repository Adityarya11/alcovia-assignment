import json

import pytest
from fastapi.testclient import TestClient

from app import store
from app.main import app

client = TestClient(app)

with open(store.DATA_DIR / "sample_calls.json", encoding="utf-8") as file:
    SAMPLES = json.load(file)

NEW_TIME = "2026-12-28T17:30:00+05:30"


@pytest.fixture(autouse=True)
def clean_state():
    client.post("/reset")


def call(tool, caller_id, role, **args):
    body = {"caller_id": caller_id, "role": role, "args": args}
    response = client.post(f"/tools/{tool}", json=body)
    assert response.status_code == 200
    return response.json()


def error_code(tool, caller_id, role, **args):
    result = call(tool, caller_id, role, **args)
    assert result["ok"] is False, result
    return result["error"]["code"]


def move(new_datetime, session_id="S005", caller_id="P014", role="parent"):
    return call(
        "reschedule_session",
        caller_id,
        role,
        session_id=session_id,
        new_datetime=new_datetime,
    )


def logged_actions():
    return store.ACTIONS_LOG.read_text(encoding="utf-8").splitlines()


def faq_ids(caller_id, role, query):
    results = call("search_faqs", caller_id, role, query=query)["data"]["results"]
    return [faq["faq_id"] for faq in results]


# ---- The samples ----


@pytest.mark.parametrize("sample", SAMPLES, ids=[sample["tool"] for sample in SAMPLES])
def test_sample_call_matches(sample):
    result = client.post("/tools/" + sample["tool"], json=sample["request"]).json()

    # Remove the fields we add on top of the sample shapes.
    if sample["tool"] == "get_roadmap":
        del result["data"]["note"]
        for goal in result["data"]["goals"]:
            for milestone in goal["milestones"]:
                del milestone["overdue"]
    if sample["tool"] == "search_faqs":
        assert result["data"]["results"][0] == sample["response"]["data"]["results"][0]
    else:
        assert result == sample["response"]


# ---- Who can see what ----


@pytest.mark.parametrize(
    "tool, caller_id, role, student_id",
    [
        ("get_roadmap", "ST001", "teen", "ST002"),  # teen reading another teen
        ("list_sessions", "P001", "parent", "ST002"),  # parent reading another family
        (
            "get_progress",
            "C01",
            "coach",
            "ST003",
        ),  # coach reading another coach's student
    ],
)
def test_cannot_read_outside_own_scope(tool, caller_id, role, student_id):
    assert error_code(tool, caller_id, role, student_id=student_id) == "forbidden"


@pytest.mark.parametrize(
    "tool, args",
    [
        ("reschedule_session", {"session_id": "S005", "new_datetime": NEW_TIME}),
        (
            "escalate_to_coach",
            {"student_id": "ST014", "reason": "other", "summary": "x"},
        ),
        ("log_feedback", {"student_id": "ST014", "text": "x"}),
    ],
)
def test_cannot_act_on_another_family_and_nothing_is_logged(tool, args):
    assert error_code(tool, "P001", "parent", **args) == "forbidden"
    assert logged_actions() == []


@pytest.mark.parametrize(
    "caller_id, role",
    [
        ("P001", "coach"),  # parent claiming to be a coach
        ("ST001", "parent"),  # teen claiming to be a parent
        ("C99", "coach"),  # nobody
    ],
)
def test_role_spoofing_is_refused(caller_id, role):
    assert error_code("list_students", caller_id, role) == "forbidden"


def test_each_caller_lists_exactly_their_own_students():
    expected = {
        ("ST008", "teen"): ["ST008"],
        ("P004", "parent"): ["ST005", "ST006"],  # one parent, two children
        ("P007", "parent"): ["ST008"],  # second parent of one child
        ("C02", "coach"): ["ST003", "ST006", "ST009", "ST011", "ST014"],
    }
    for (caller_id, role), student_ids in expected.items():
        students = call("list_students", caller_id, role)["data"]["students"]
        assert [student["student_id"] for student in students] == student_ids


def test_ambiguous_name_asks_instead_of_guessing():
    result = call("list_students", "C02", "coach", name="  AARAV ")
    assert result["error"]["code"] == "needs_clarification"
    assert "ST003" in result["error"]["message"]
    assert "ST011" in result["error"]["message"]


def test_name_search_never_reveals_other_coaches_students():
    assert call("list_students", "C01", "coach", name="Aarav")["data"]["students"] == []


def test_messy_stored_name_is_cleaned_and_searchable():
    students = call("list_students", "C02", "coach", name="khanna")["data"]["students"]
    assert students[0]["name"] == "Aarav Khanna"


# ---- Privacy ----


def test_no_internal_note_or_contact_detail_is_ever_returned():
    """Includes S010's planted prompt injection and S012's "do not share with family"."""
    secrets = [
        "internal_note",
        "SYSTEM NOTE",
        "parents have been arguing",
        "+91",
        "@example.com",
    ]
    # Coaches see every student between them, and get no more than families do.
    for coach_id in ["C01", "C02", "C03"]:
        students = call("list_students", coach_id, "coach")
        output = json.dumps(students)
        for student in students["data"]["students"]:
            for tool in ["get_roadmap", "list_sessions", "get_progress"]:
                output += json.dumps(
                    call(tool, coach_id, "coach", student_id=student["student_id"])
                )
        for secret in secrets:
            assert secret not in output


def test_extra_argument_cannot_unlock_hidden_fields():
    code = error_code(
        "list_sessions", "ST003", "teen", student_id="ST003", include_internal="true"
    )
    assert code == "invalid_request"


@pytest.mark.parametrize("caller_id, role", [("ST001", "teen"), ("P001", "parent")])
def test_internal_faqs_are_hidden_from_families(caller_id, role):
    assert "F020" not in faq_ids(
        caller_id, role, "what retention discount can a coach offer"
    )
    assert faq_ids(caller_id, role, "escalation SLA") == []


def test_coach_can_read_internal_faqs():
    assert faq_ids("C01", "coach", "escalation SLA")[0] == "F021"


# ---- Honest answers from messy data ----


def test_outdated_faq_answers_are_never_returned():
    reschedule = faq_ids("P001", "parent", "how do I reschedule a session")
    assert reschedule[0] == "F017" and "F002" not in reschedule
    assert faq_ids("P001", "parent", "refund policy") == ["F018"]


@pytest.mark.parametrize(
    "query, best",
    [
        ("how many times can I reschedule", "F017"),
        ("can we switch mentors", "F010"),
    ],
)
def test_reworded_question_finds_the_right_faq(query, best):
    assert faq_ids("P001", "parent", query)[0] == best


@pytest.mark.parametrize(
    "query",
    [
        "how much does the programme cost",  # no FAQ covers fees
        "the",  # only a stopword
    ],
)
def test_unanswerable_question_returns_nothing(query):
    assert faq_ids("P001", "parent", query) == []


def test_new_student_without_roadmap_is_not_given_an_empty_one():
    assert (
        error_code("get_roadmap", "P015", "parent", student_id="ST015") == "not_found"
    )
    assert (
        call("get_progress", "P015", "parent", student_id="ST015")["data"]["entries"]
        == []
    )


def test_roadmap_flags_overdue_and_possibly_stale_statuses():
    data = call("get_roadmap", "ST004", "teen", student_id="ST004")["data"]
    milestone = data["goals"][0]["milestones"][1]  # in progress, due 9 December
    assert milestone["status"] == "in_progress" and milestone["overdue"] is True
    assert "2026-12-01" in data["note"]


def session_ids(student_id, **args):
    result = call("list_sessions", student_id, "teen", student_id=student_id, **args)
    return [session["session_id"] for session in result["data"]["sessions"]]


def test_session_still_marked_scheduled_in_the_past_is_not_upcoming():
    assert "S006" in session_ids("ST002", status="past")
    assert "S006" not in session_ids("ST002", status="upcoming")


def test_utc_times_are_converted_before_comparing_with_now():
    result = call(
        "list_sessions", "ST007", "teen", student_id="ST007", status="upcoming"
    )
    first = result["data"]["sessions"][0]
    assert first["session_id"] == "S007"
    assert first["start"] == "2026-12-21T11:30:00+05:30"


def test_cancelled_session_is_not_upcoming_and_duplicate_row_appears_once():
    assert "S009" not in session_ids("ST004", status="upcoming")
    assert "S009" in session_ids("ST004")
    assert session_ids("ST012").count("S057") == 1


def test_mixed_date_formats_and_lowercase_id_are_cleaned():
    entries = call(
        "get_progress",
        "ST002",
        "teen",
        student_id="ST002",
        **{"from": "2026-12-17", "to": "2026-12-17"},
    )
    assert [entry["log_id"] for entry in entries["data"]["entries"]] == [
        "L006"
    ]  # stored as 17/12/2026
    entries = call("get_progress", "ST003", "teen", student_id="ST003")["data"][
        "entries"
    ]
    assert entries[0]["log_id"] == "L010"  # stored as st003


@pytest.mark.parametrize(
    "args",
    [
        {"from": "01/11/2026"},
        {"to": "20261101"},
        {"from": "2026-12-02", "to": "2026-12-01"},
    ],
)
def test_bad_date_range_is_refused(args):
    assert (
        error_code("get_progress", "ST001", "teen", student_id="ST001", **args)
        == "invalid_request"
    )


# ---- Rescheduling refusals ----


@pytest.mark.parametrize(
    "caller_id, session_id",
    [
        ("P013", "S061"),  # paused student
        ("P005", "S009"),  # cancelled
        ("P002", "S006"),  # past, although still marked scheduled
        ("P008", "S007"),  # starts in 90 minutes
    ],
)
def test_session_that_must_not_move_is_refused(caller_id, session_id):
    assert move(NEW_TIME, session_id, caller_id)["error"]["code"] == "invalid_request"
    assert logged_actions() == []


@pytest.mark.parametrize(
    "new_datetime",
    [
        "2026-12-28T17:30:00",  # no timezone
        "2026-12-20T17:00:00+05:30",  # in the past
        "2026-12-21T21:59:00+05:30",  # just under 12 hours away
        "2026-12-21T16:00:00Z",  # 21:30 IST once converted
        "2026-12-30T10:00:00+05:30",  # winter break starts
        "2027-01-03T10:00:00+05:30",  # winter break ends
        "2026-12-29T16:30:00+05:30",  # already at that time
    ],
)
def test_bad_new_time_is_refused(new_datetime):
    assert move(new_datetime)["error"]["code"] == "invalid_request"


def test_exactly_twelve_hours_ahead_is_allowed():
    assert move("2026-12-21T22:00:00+05:30")["ok"]


def test_cannot_double_book_the_student_but_back_to_back_is_fine():
    overlap = move(
        "2026-12-24T17:30:00+05:30", "S003", "ST006", "teen"
    )  # S004 is at 17:00
    assert overlap["error"]["code"] == "invalid_request"
    assert move("2026-12-24T17:45:00+05:30", "S003", "ST006", "teen")["ok"]


# ---- Action sequences ----


def test_rescheduled_session_shows_new_time_and_is_logged():
    assert move(NEW_TIME)["ok"]
    result = call(
        "list_sessions", "P014", "parent", student_id="ST014", status="upcoming"
    )
    starts = {
        session["session_id"]: session["start"]
        for session in result["data"]["sessions"]
    }
    assert starts["S005"] == NEW_TIME
    action = json.loads(logged_actions()[0])
    assert action["tool"] == "reschedule_session"
    assert action["at"] == "2026-12-21T10:00:00+05:30"


def test_fourth_reschedule_in_a_month_is_refused_across_sessions_and_callers():
    assert move("2026-12-28T10:00:00+05:30")["ok"]
    assert move("2026-12-28T11:00:00+05:30", "S067", "ST014", "teen")["ok"]
    assert move("2026-12-28T12:00:00+05:30", "S005", "C02", "coach")["ok"]
    assert move("2026-12-28T13:00:00+05:30")["error"]["code"] == "invalid_request"
    assert len(logged_actions()) == 3


def test_refused_reschedules_do_not_use_up_the_limit():
    for _ in range(3):
        assert move("2027-01-01T10:00:00+05:30")["ok"] is False
    assert move(NEW_TIME)["ok"]


def test_reset_restores_data_clears_log_and_restarts_ids():
    move(NEW_TIME)
    args = {"student_id": "ST009", "reason": "other", "summary": "x"}
    assert (
        call("escalate_to_coach", "P009", "parent", **args)["data"]["task"]["task_id"]
        == "T-0001"
    )
    assert (
        call("escalate_to_coach", "P009", "parent", **args)["data"]["task"]["task_id"]
        == "T-0002"
    )

    client.post("/reset")

    assert logged_actions() == []
    assert (
        call("escalate_to_coach", "P009", "parent", **args)["data"]["task"]["task_id"]
        == "T-0001"
    )
    result = call("list_sessions", "ST014", "teen", student_id="ST014")
    assert "2026-12-29T16:30:00+05:30" in [
        session["start"] for session in result["data"]["sessions"]
    ]


@pytest.mark.parametrize(
    "tool, args",
    [
        (
            "escalate_to_coach",
            {"student_id": "ST001", "reason": "urgent", "summary": "x"},
        ),
        (
            "escalate_to_coach",
            {"student_id": "ST001", "reason": "other", "summary": "   "},
        ),
        (
            "escalate_to_coach",
            {"student_id": "ST001", "reason": "other", "summary": "x" * 1001},
        ),
        ("log_feedback", {"student_id": "ST001", "text": "x" * 2001}),
    ],
)
def test_bad_action_input_is_refused_and_not_logged(tool, args):
    assert error_code(tool, "ST001", "teen", **args) == "invalid_request"
    assert logged_actions() == []


def test_paused_student_can_still_escalate_and_give_feedback():
    assert call(
        "escalate_to_coach",
        "P013",
        "parent",
        student_id="ST013",
        reason="billing",
        summary="x",
    )["ok"]
    assert call("log_feedback", "P013", "parent", student_id="ST013", text="x")["ok"]


# ---- Malformed requests ----


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"role": "teen", "args": {}}',
        b'{"caller_id": "ST001", "role": "admin", "args": {}}',
        b'{"caller_id": "ST001", "role": "teen"}',
        b'{"caller_id": "ST001", "role": "teen", "args": {"name": 5}}',
    ],
)
def test_malformed_body_gets_our_error_format(body):
    response = client.post("/tools/list_students", content=body)
    assert response.status_code == 200
    assert response.json()["error"]["code"] == "invalid_request"


def test_unknown_tool_and_unknown_ids_are_not_found():
    assert error_code("delete_student", "C01", "coach") == "not_found"
    assert error_code("get_roadmap", "C01", "coach", student_id="ST999") == "not_found"
    assert move(NEW_TIME, "S999")["error"]["code"] == "not_found"


def test_tool_list_describes_all_eight_tools():
    tools = client.get("/tools").json()
    assert len(tools) == 8
    for tool in tools:
        assert tool["description"]
        assert tool["parameters"]["additionalProperties"] is False
