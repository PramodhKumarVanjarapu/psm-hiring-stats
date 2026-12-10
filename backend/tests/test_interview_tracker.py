from datetime import datetime, timezone

import mongomock
import pytest
from fastapi.testclient import TestClient

from app import db, interviews
from app.auth import make_token
from app.config import settings
from app.main import app

TRACKER = "/api/v1/interviews"
TODAY = "2026-12-10"
YESTERDAY = "2026-12-09"
COORDINATOR = "coordinator@example.com"
DRIVE = {"company": "Aster", "role": "Engineer", "openings": 3, "status": "Active"}


@pytest.fixture
def client(monkeypatch):
    fake = mongomock.MongoClient(tz_aware=True).analytics
    db.set_db(fake)
    monkeypatch.setattr(settings, "jwt_secret", "interview-tests")
    monkeypatch.setattr(settings, "api_key", "automation-key")
    # 21:00 UTC on the 9th is already the 10th in India.
    monkeypatch.setattr(interviews, "now_utc", lambda: datetime(2026, 12, 9, 21, 0, tzinfo=timezone.utc))
    team = [
        {"_id": COORDINATOR, "role": "editor"},
        {"_id": "reviewer@example.com", "role": "viewer"},
        {"_id": "admin@example.com", "role": "admin"},
    ]
    fake.users.insert_many(team)
    try:
        with TestClient(app, headers={"Authorization": "Bearer " + make_token(team[0])}) as api:
            api.db = fake
            api.reviewer = {"Authorization": "Bearer " + make_token(team[1])}
            api.admin = {"Authorization": "Bearer " + make_token(team[2])}
            yield api
    finally:
        db.set_db(None)


def call(client, method, path, body=None, status=200, **kwargs):
    response = client.request(method, TRACKER + path, json=body, **kwargs)
    assert response.status_code == status, response.text
    return response.json()


def student(client, sid="S1", name="Mira Shah", product="Academy"):
    client.db.students.insert_one({"_id": sid, "name": name, "category": product})


def drive(client, jid="J1", **overrides):
    fields = {**DRIVE, **overrides}
    client.db.jobs.insert_one({"_id": jid, "job_id": jid, "company": fields["company"], "role": fields["role"]})
    for sid in client.db.students.distinct("_id"):
        client.db.applications.insert_one({"_id": f"{jid}:{sid}", "job_key": jid, "job_id": jid, "student_id": sid, "stages": {}})
    return call(client, "PUT", f"/drives/{jid}", {"status": fields["status"], "openings": fields["openings"]})


def schedule(client, jid="J1", sids=None, round_name="TR1", date=TODAY, status=200):
    return call(
        client, "POST", "/schedule",
        {"job_id": jid, "student_ids": sids or ["S1"], "round": round_name, "scheduled_date": date}, status=status,
    )


def daily(client, **params):
    return call(client, "GET", "/daily", params=params)


def update(client, row, **fields):
    path = "/applications/" + row["application_id"] + "/attempts/" + row["id"]
    attempt = call(client, "GET", path)
    return call(client, "PUT", path, {"revision": attempt["revision"], **fields})


def outcome(client, app_row, value):
    return call(client, "PUT", "/applications/" + app_row["id"] + "/outcome",
                {"revision": app_row["revision"], "outcome": value})


def test_phone_lookup_matches_only_job_candidates_and_reports_bad_lines(client):
    for i in range(1, 4):
        sid = f"S{i}"
        student(client, sid)
        client.db.students.update_one({"_id": sid}, {"$set": {"mobile": f"900000000{i}"}})
    drive(client)
    client.db.applications.delete_one({"_id": "J1:S3"})
    client.db.applications.update_one({"_id": "J1:S2"}, {"$set": {"student_id": "OLD-S2"}})
    client.db.students.update_one({"_id": "S2"}, {"$set": {"merged_from": ["OLD-S2"]}})
    path = "/drives/J1/candidates/lookup"
    payload = {"phone_numbers": "\n +91 (90000) 00001 \r\n9000000002.0\n09000000001\n1234\n9000000003\n9000000009\n"
                                "9000000001,9000000002"}
    call(client, "POST", path, payload, headers=client.reviewer, status=403)
    assert call(client, "POST", path, {"phone_numbers": "9000000001\n" * 101}, status=422)
    items = call(client, "POST", path, payload)["items"]
    assert [(item["line"], item["status"]) for item in items] == [
        (2, "Matched"), (3, "Matched"), (4, "Duplicate number"), (5, "Invalid phone number"),
        (6, "Not a candidate for this job"), (7, "Not a candidate for this job"), (8, "Invalid phone number"),
    ]
    assert all(item["candidate"] is None for item in items[2:])
    assert not daily(client)["items"]

    matched = [item["candidate"] for item in items if item["candidate"]]
    assert [item["schedulable_rounds"] for item in matched] == [["TR1"], ["TR1"]]
    assert [item["status"] for item in schedule(client, sids=[candidate["student_id"] for candidate in matched])["items"]] == [
        "Scheduled", "Scheduled",
    ]
    assert call(client, "POST", path, {"phone_numbers": "9000000001"})["items"][0]["status"] == "No round ready to schedule"
    first = next(item for item in daily(client)["items"] if item["student_id"] == "S1")
    update(client, first, attendance="Attended", result="Selected for next round", next_round="TR2")
    client.db.applications.delete_one({"_id": "J1:S1"})
    existing = call(client, "POST", path, {"phone_numbers": "9000000001"})["items"][0]
    assert existing["candidate"]["schedulable_rounds"] == ["TR2"]


def test_saved_job_and_its_candidates_are_available_without_adding_a_drive(client):
    run = {
        "run_id": "tracker-run", "job_id": "j1", "company": "Aster", "role": "Engineer",
        "stages": {"TA": {"present": True, "unique": 1}},
        "candidates": [{"stage": "TA", "user_id": "uid-1", "name": "Mira Shah", "category": "Academy"}],
    }
    response = client.post("/api/v1/runs", json=run)
    assert response.status_code == 200, response.text
    records = call(client, "GET", "/drives")
    assert [(r["job_id"], r["company"], r["status"]) for r in records] == [("J1", "Aster", "Active")]
    assert client.db.interview_drives.count_documents({}) == 0
    student(client, "S2", "Unrelated Student", "External")
    candidates = call(client, "GET", "/drives/J1/candidates", params={"q": "uid-1"})
    assert candidates["total"] == 1 and candidates["items"][0]["name"] == "Mira Shah"
    sid = candidates["items"][0]["student_id"]
    assert sid.startswith("stu_")
    schedule(client, sids=[sid, "S2"], status=409)
    assert not daily(client)["items"]
    schedule(client, sids=[sid])
    row = daily(client)["items"][0]
    assert (row["student_id"], row["job_id"]) == (sid, "J1")
    assert call(client, "GET", "/students/" + sid)["applications"][0]["id"] == row["application_id"]
    assert call(client, "POST", "/drives", {"job_id": "J2", "status": "Active"}, status=405)
    assert call(client, "PUT", "/drives/missing", {"status": "Closed"}, status=404)

    update(client, row, attendance="Attended", result="Selected for next round", next_round="TR2")
    next_run = {**run, "run_id": "tracker-next-run", "company": "New Aster", "candidates": []}
    response = client.post("/api/v1/runs", json=next_run)
    assert response.status_code == 200, response.text
    assert call(client, "GET", "/drives/J1/candidates")["total"] == 0
    assert daily(client, company="New Aster")["items"][0]["application_id"] == row["application_id"]
    schedule(client, sids=[sid], round_name="TR2", date="2026-12-11")
    assert daily(client, scheduled_date="2026-12-11")["items"][0]["application_id"] == row["application_id"]


def test_daily_ist_unique_students_batch_retry_and_filters(client):
    student(client)
    student(client, "S2", "John Rao", "External")
    drive(client)
    drive(client, "J2", company="Birch", role="Analyst")
    assert [r["status"] for r in schedule(client, sids=["S1", "S2", "S1"], round_name=" tr1 ")["items"]] == [
        "Scheduled", "Scheduled",
    ]
    assert schedule(client)["items"][0]["status"] == "Already scheduled"
    schedule(client, "J2")
    report = daily(client)
    assert (report["totals"]["attempts"], report["totals"]["unique_students"]) == (3, 2)
    academy = daily(client, product="academy")
    assert academy["totals"]["attempts"] == 2 and academy["totals"]["unique_students"] == 1
    assert [r["job_id"] for r in daily(client, company="birch", role="Analyst", round="tr1")["items"]] == ["J2"]
    assert daily(client, scheduled_date=YESTERDAY)["items"] == []
    assert {r["student_id"] for r in call(client, "GET", "/students", params={"q": "s1"})["items"]} == {"S1"}
    assert call(client, "GET", "/students", params={"q": "shah"})["total"] == 1
    funnel = call(client, "GET", "/funnel")
    assert (funnel["active_applications"], funnel["unique_students"]) == (3, 2)


def test_existing_interview_remains_accessible_for_a_legacy_drive(client):
    student(client)
    drive(client)
    schedule(client)
    row = daily(client)["items"][0]
    client.db.interview_students.insert_one({"_id": "OLD-ID", "name": "Previous Tracker Student", "product": "Academy"})
    client.db.interview_drives.update_one({"_id": "J1"}, {"$set": {"company": "Previous Company"}})
    client.db.interview_applications.update_one(
        {"_id": row["application_id"]}, {"$set": {"student_id": "OLD-ID"}, "$unset": {"job_details": ""}},
    )
    client.db.jobs.delete_one({"_id": "J1"})
    assert call(client, "GET", "/drives") == []
    original = call(client, "GET", "/students/OLD-ID")["applications"][0]
    assert original["attempts"][0]["id"] == row["id"]
    archived = call(client, "GET", "/drives/J1")
    assert archived["company"] == "Previous Company" and not archived["has_job"]
    assert call(client, "GET", "/drives/J1/rounds")["items"][0]["student_id"] == "OLD-ID"
    schedule(client, sids=["OLD-ID"], status=404)
    call(client, "DELETE", "/drives/J1", params={"confirm": True}, headers=client.admin)
    assert daily(client)["items"] == []
    call(client, "GET", "/drives/J1", status=404)
    assert call(client, "GET", "/students/OLD-ID")["applications"] == []


def test_student_merge_keeps_the_interview_with_the_job_candidate(client):
    student(client)
    drive(client)
    schedule(client)
    first = daily(client)["items"][0]
    update(client, first, attendance="Postponed")
    student(client, "S2")
    response = client.post("/api/v1/students/merge", json={"keep_id": "S2", "merge_id": "S1"})
    assert response.status_code == 200, response.text
    assert daily(client)["items"][0]["student_id"] == "S2"
    assert call(client, "GET", "/drives/J1/candidates")["items"][0]["student_id"] == "S2"
    schedule(client, sids=["S2"], date="2026-12-11")
    second = daily(client, scheduled_date="2026-12-11")["items"][0]
    assert second["application_id"] == first["application_id"]
    assert len(call(client, "GET", "/students/S2")["applications"][0]["attempts"]) == 2


def test_postponed_attempt_and_tr2_waiting_preserve_history(client):
    student(client)
    drive(client)
    schedule(client, date=YESTERDAY)
    original = daily(client, scheduled_date=YESTERDAY)["items"][0]
    assert original["display_attendance"] == "Attendance unrecorded"
    update(client, original, attendance="Postponed", feedback="Company requested a new date.")
    schedule(client)
    assert daily(client, scheduled_date=YESTERDAY)["items"][0]["display_attendance"] == "Postponed"
    current = daily(client)["items"][0]
    assert current["display_attendance"] == "Scheduled"
    assert current["application_id"] == original["application_id"]
    update(client, current, attendance="Attended", result="Selected for next round", next_round="tr2")
    app_row = call(client, "GET", "/funnel")["items"][0]
    assert (app_row["current_round"], app_row["current_status"]) == ("TR2", "Awaiting scheduling")
    profile = call(client, "GET", "/students/S1")
    assert len(profile["applications"]) == 1
    assert [a["attendance"] for a in profile["applications"][0]["attempts"]] == ["Attended", "Postponed"]
    assert profile["applications"][0]["attempts"][0]["result"] == "Selected for next round"
    audit = call(client, "GET", "/applications/" + current["application_id"] + "/attempts/" + current["id"])["audit"]
    assert audit[-1]["by"] == COORDINATOR and datetime.fromisoformat(audit[-1]["at"]).hour == 21
    assert audit[-1]["changes"]["next_round"] == {"from": None, "to": "TR2"}


def test_new_applications_start_at_the_first_round_and_follow_each_step(client):
    student(client)
    student(client, "S2", "Zara Rao")
    drive(client)
    schedule(client, round_name="MR", status=409)
    schedule(client, round_name="TR2", status=409)
    assert not daily(client)["items"]
    assert [row["schedulable_rounds"] for row in call(client, "GET", "/drives/J1/candidates")["items"]] == [["TR1"], ["TR1"]]
    schedule(client)
    tr1 = daily(client, round="TR1")["items"][0]
    path = "/applications/" + tr1["application_id"] + "/attempts/" + tr1["id"]
    detail = call(client, "GET", path)
    assert detail["next_round_options"] == ["TR2"]
    call(client, "PUT", path, {
        "revision": detail["revision"], "attendance": "Attended", "result": "Selected for next round", "next_round": "MR",
    }, status=422)
    update(client, tr1, attendance="Attended", result="Selected for next round", next_round="TR2")
    schedule(client, round_name="MR", status=409)
    schedule(client, sids=["S1", "S2"], round_name="TR2", status=409)
    assert daily(client)["totals"]["attempts"] == 1
    schedule(client, round_name="TR2")
    schedule(client, round_name="MR", status=409)
    tr2 = daily(client, round="TR2")["items"][0]
    update(client, tr2, attendance="Attended", result="Selected for next round", next_round="MR")
    schedule(client, round_name="MR")
    assert [group["round"] for group in daily(client)["groups"]] == ["TR1", "TR2", "MR"]


def test_a_saved_skip_needs_correction_before_scheduling(client):
    student(client)
    drive(client)
    schedule(client)
    tr1 = daily(client)["items"][0]
    update(client, tr1, attendance="Attended", result="Selected for next round", next_round="TR2")
    client.db.interview_applications.update_one(
        {"_id": tr1["application_id"]}, {"$set": {"attempts.0.next_round": "MR"}},
    )
    assert call(client, "GET", "/drives/J1/candidates")["items"][0]["schedulable_rounds"] == []
    schedule(client, round_name="MR", status=409)
    update(client, tr1, attendance="Attended", result="Selected for next round", next_round="TR2")
    schedule(client, round_name="TR2")


def test_completed_tr2_cannot_be_scheduled_again_after_mr(client):
    student(client)
    drive(client)
    candidates_path = "/drives/J1/candidates"
    assert call(client, "GET", candidates_path)["items"][0]["schedulable_rounds"] == ["TR1"]
    schedule(client, round_name="TR4", status=422)
    schedule(client, date=YESTERDAY)
    tr1 = daily(client, scheduled_date=YESTERDAY)["items"][0]
    update(client, tr1, attendance="Attended", result="Selected for next round", next_round="TR2")
    schedule(client, round_name="TR2")
    tr2 = daily(client)["items"][0]
    result = update(client, tr2, attendance="Attended", result="Selected for next round", next_round="MR")
    assert result["next_round_options"] == ["MR"]
    assert call(client, "GET", candidates_path)["items"][0]["schedulable_rounds"] == ["MR"]
    schedule(client, round_name="MR")
    assert call(client, "GET", candidates_path)["items"][0]["schedulable_rounds"] == []
    assert schedule(client, round_name="MR")["items"][0]["status"] == "Already scheduled"
    schedule(client, round_name="TR 2", status=409)
    mr = daily(client, round="MR")["items"][0]
    mr_path = "/applications/" + mr["application_id"] + "/attempts/" + mr["id"]
    detail = call(client, "GET", mr_path)
    assert detail["next_round_options"] == []
    call(client, "PUT", mr_path, {
        "revision": detail["revision"], "attendance": "Attended", "result": "Selected for next round", "next_round": "TR2",
    }, status=422)

    # Old next-round values entered before validation cannot book a previously completed TR2.
    client.db.interview_applications.update_one({"_id": mr["application_id"]}, {"$set": {
        "attempts.2.attendance": "Attended", "attempts.2.result": "Selected for next round", "attempts.2.next_round": "TR-2",
    }})
    schedule(client, round_name="TR2", status=409)
    assert len(daily(client, round="TR2")["items"]) == 1
    legacy_attempt = client.db.interview_applications.find_one({"_id": mr["application_id"]})["attempts"][1]
    legacy_attempt.update(
        id="legacy-repeat-tr2", scheduled_date="2026-12-12", attendance="Scheduled", result=None, next_round=None,
    )
    client.db.interview_applications.update_one({"_id": mr["application_id"]}, {"$push": {"attempts": legacy_attempt}})
    funnel = call(client, "GET", "/funnel")["items"][0]
    assert funnel["current_round"] == "MR"
    assert funnel["current_attempt"]["id"] == mr["id"]
    old_booking = daily(client, scheduled_date="2026-12-12")["items"][0]
    assert old_booking["id"] == "legacy-repeat-tr2" and not old_booking["is_current"]
    update(client, old_booking, attendance="Cancelled")

    update(client, mr, attendance="Postponed")
    assert call(client, "GET", candidates_path)["items"][0]["schedulable_rounds"] == ["MR"]
    schedule(client, round_name="MR", date="2026-12-11")
    assert daily(client, round="MR")["items"][0]["display_attendance"] == "Postponed"
    assert daily(client, scheduled_date="2026-12-11")["items"][0]["round"] == "MR"


def test_legacy_round_spellings_are_grouped_and_cannot_repeat_completed_rounds(client):
    student(client)
    drive(client)
    schedule(client, round_name="TR1")
    row = daily(client)["items"][0]
    client.db.interview_applications.update_one(
        {"_id": row["application_id"]}, {"$set": {"attempts.0.round": "TR 1"}},
    )
    assert daily(client, round="TR-1")["groups"][0]["round"] == "TR1"
    assert schedule(client, round_name="TR1")["items"][0]["status"] == "Already scheduled"
    update(client, row, attendance="Attended", result="Selected for next round", next_round=" tr-2 ")
    schedule(client, round_name="TR 1", status=409)
    assert call(client, "GET", "/drives/J1/candidates")["items"][0]["schedulable_rounds"] == ["TR2"]


def test_pending_hold_rejected_and_confirmed_hires(client):
    for sid in ["S1", "S2", "S3"]:
        student(client, sid)
    assert drive(client)["hiring_outcome"] == "No hires yet"
    schedule(client, sids=["S1", "S2", "S3"])
    rows = {r["student_id"]: r for r in daily(client)["items"]}
    update(client, rows["S1"], attendance="Attended")
    update(client, rows["S2"], attendance="Attended", result="On hold")
    rejection = update(client, rows["S3"], attendance="Attended", result="Rejected", rejection_reason="Round criteria")
    assert rejection["audit"][-1]["changes"]["final_outcome"]["to"] == "Not hired"
    funnel = call(client, "GET", "/funnel")
    assert funnel["statuses"] == {"Awaiting results": 1, "On hold": 1}
    drive_rounds = call(client, "GET", "/drives/J1/rounds")
    assert drive_rounds["groups"][0]["results"]["Rejected"] == 1
    assert [r["student_id"] for r in drive_rounds["items"] if r["result"] == "Rejected"] == ["S3"]
    outcome(client, next(app for app in funnel["items"] if app["student_id"] == "S2"), "Hired")
    record = call(client, "GET", "/drives/J1")
    assert (record["status"], record["hired"], record["active_applications"], record["not_hired"]) == ("Active", 1, 1, 1)
    assert record["remaining_openings"] == 2
    assert next(a for a in record["applications"] if a["student_id"] == "S2")["decision"]["by"] == COORDINATOR
    drive(client, "J2")
    closed = call(client, "PUT", "/drives/J2", {**DRIVE, "status": "Closed"})
    assert closed["hiring_outcome"] == "Closed without a hire"
    schedule(client, "J2", status=409)


@pytest.mark.parametrize("attendance", ["No-show", "Cancelled"])
def test_missed_attempt_stays_open_until_rescheduled_or_closed(client, attendance):
    student(client)
    drive(client)
    schedule(client, date=YESTERDAY)
    first = daily(client, scheduled_date=YESTERDAY)["items"][0]
    update(client, first, attendance=attendance)
    assert call(client, "GET", "/funnel")["statuses"] == {"Awaiting follow-up": 1}
    schedule(client)
    second = daily(client)["items"][0]
    update(client, second, attendance="Cancelled")
    app_row = call(client, "GET", "/funnel")["items"][0]
    outcome(client, app_row, "Not hired")
    assert call(client, "GET", "/funnel")["active_applications"] == 0
    history = call(client, "GET", "/students/S1")["applications"][0]
    assert history["final_outcome"] == "Not hired"
    assert history["attempts"][-1]["attendance"] == attendance


def test_validation_and_stale_revisions_leave_records_consistent(client):
    student(client)
    student(client, "S2")
    drive(client)
    schedule(client, sids=["S2", "missing"], status=404)
    assert daily(client)["items"] == []
    schedule(client)
    row = daily(client)["items"][0]
    path = "/applications/" + row["application_id"] + "/attempts/" + row["id"]
    revision = call(client, "GET", path)["revision"]
    call(client, "PUT", path, {"revision": revision, "attendance": "No-show", "result": "Rejected"}, status=422)
    call(client, "PUT", path, {"revision": revision, "attendance": "Attended", "result": "Selected for next round"}, status=422)
    update(client, row, attendance="Attended", result="Selected for next round", next_round="TR2")
    call(client, "PUT", path, {"revision": revision, "attendance": "Cancelled"}, status=409)
    schedule(client, sids=["S2", "S1"], status=409)
    assert len(daily(client)["items"]) == 1
    schedule(client, round_name="TR2", date="2026-12-11")
    future = daily(client, scheduled_date="2026-12-11")["items"][0]
    future_path = "/applications/" + future["application_id"] + "/attempts/" + future["id"]
    call(client, "PUT", future_path, {"revision": call(client, "GET", future_path)["revision"], "attendance": "Attended"}, status=422)
    update(client, row, attendance="Attended", result="Rejected")
    assert call(client, "GET", "/funnel")["items"] == []
    assert daily(client, scheduled_date="2026-12-11")["items"] == []


def test_team_sign_in_and_read_only_review(client):
    student(client)
    drive(client)
    schedule(client)
    assert call(client, "GET", "/daily", headers=client.reviewer)["totals"]["attempts"] == 1
    call(client, "PUT", "/drives/J1", {"status": "Closed"}, headers=client.reviewer, status=403)
    row = daily(client)["items"][0]
    path = "/applications/" + row["application_id"] + "/attempts/" + row["id"]
    detail = call(client, "GET", path, headers=client.reviewer)
    call(client, "PUT", path, {"revision": detail["revision"], "attendance": "Attended"}, headers=client.reviewer, status=403)
    call(client, "GET", "/funnel", headers={"X-API-Key": "automation-key"}, status=401)


def test_delete_attempt_updates_totals_and_reopens_an_application_after_rejection(client):
    student(client)
    drive(client)
    schedule(client, date=YESTERDAY)
    tr1 = daily(client, scheduled_date=YESTERDAY)["items"][0]
    update(client, tr1, attendance="Attended", result="Selected for next round", next_round="TR2")
    schedule(client, round_name="TR2")
    tr2 = daily(client)["items"][0]
    rejected = update(client, tr2, attendance="Attended", result="Rejected")
    assert call(client, "GET", "/drives/J1")["not_hired"] == 1
    path = "/applications/" + tr2["application_id"] + "/attempts/" + tr2["id"]
    confirm = {"confirm": True, "revision": rejected["revision"]}
    call(client, "DELETE", path, params={"revision": rejected["revision"]}, status=400)
    call(client, "DELETE", path, params=confirm, headers=client.reviewer, status=403)
    call(client, "DELETE", path, params={**confirm, "revision": rejected["revision"] - 1}, status=409)
    assert call(client, "DELETE", path, params=confirm)["application_removed"] is False
    assert daily(client)["totals"]["attempts"] == 0
    assert call(client, "GET", "/drives/J1")["not_hired"] == 0
    assert call(client, "GET", "/funnel")["statuses"] == {"Awaiting scheduling": 1}
    assert call(client, "GET", "/students/S1")["applications"][0]["current_round"] == "TR2"
    call(client, "GET", path, status=404)
    schedule(client, round_name="TR2")


def test_deleting_last_attempt_preserves_only_a_separately_recorded_outcome(client):
    student(client)
    drive(client)
    schedule(client)
    app_row = call(client, "GET", "/funnel")["items"][0]
    attempt = app_row["current_attempt"]
    path = "/applications/" + app_row["id"] + "/attempts/" + attempt["id"]
    assert call(client, "DELETE", path, params={"confirm": True, "revision": app_row["revision"]})["application_removed"]
    assert call(client, "GET", "/students/S1")["applications"] == []
    assert call(client, "GET", "/funnel")["active_applications"] == 0

    schedule(client)
    app_row = call(client, "GET", "/funnel")["items"][0]
    outcome(client, app_row, "Hired")
    attempt = app_row["current_attempt"]
    path = "/applications/" + app_row["id"] + "/attempts/" + attempt["id"]
    assert not call(client, "DELETE", path, params={"confirm": True, "revision": app_row["revision"] + 1})["application_removed"]
    assert not daily(client)["items"]
    remaining = call(client, "GET", "/students/S1")["applications"][0]
    assert remaining["decision"]["outcome"] == "Hired"
    assert remaining["attempts"] == [] and remaining["current_attempt"] is None
    assert call(client, "GET", "/drives/J1")["hired"] == 1
    result = call(client, "DELETE", "/applications/" + remaining["id"],
                  params={"confirm": True, "revision": remaining["revision"]})
    assert result["attempts_deleted"] == 0
    assert call(client, "GET", "/drives/J1")["hired"] == 0


def test_delete_application_removes_its_interviews_but_retains_job_candidate(client):
    student(client)
    drive(client)
    schedule(client, date=YESTERDAY)
    update(client, daily(client, scheduled_date=YESTERDAY)["items"][0], attendance="Postponed")
    schedule(client)
    record = call(client, "GET", "/funnel")["items"][0]
    remove = call(client, "DELETE", "/applications/" + record["id"],
                  params={"confirm": True, "revision": record["revision"]})
    assert remove["attempts_deleted"] == 2
    assert call(client, "GET", "/drives/J1/rounds")["groups"] == []
    assert call(client, "GET", "/drives/J1")["active_applications"] == 0
    assert call(client, "GET", "/students/S1")["applications"] == []
    assert call(client, "GET", "/drives/J1/candidates")["total"] == 1


def test_delete_job_removes_tracker_drive_and_updates_student_history(client):
    student(client)
    drive(client)
    drive(client, "J2")
    schedule(client)
    schedule(client, "J2")
    client.db.job_stats.insert_one({"_id": "run-id-1", "job_key": "J1"})
    client.db.analyses.insert_one({"_id": "run-id-1", "job_id": "J1", "status": "saved"})
    params = {"confirm": True}
    assert client.delete("/api/v1/jobs/J1", params=params).status_code == 403
    response = client.delete("/api/v1/jobs/J1", params=params, headers=client.admin)
    assert response.status_code == 200, response.text
    assert response.json()["saved_analyses_deleted"] == response.json()["interview_applications_deleted"] == 1
    assert client.db.interview_drives.find_one({"_id": "J1"}) is None
    assert [record["job_id"] for record in call(client, "GET", "/drives")] == ["J2"]
    assert [record["job_id"] for record in call(client, "GET", "/students/S1")["applications"]] == ["J2"]
    assert [record["job_id"] for record in daily(client)["items"]] == ["J2"]
    call(client, "GET", "/drives/J1/rounds", status=404)


def test_reset_drive_keeps_saved_job_runs_and_candidates(client):
    student(client)
    drive(client)
    drive(client, "J2")
    schedule(client)
    schedule(client, "J2")
    j1_application = next(a for a in call(client, "GET", "/funnel")["items"] if a["job_id"] == "J1")
    outcome(client, j1_application, "Hired")
    call(client, "PUT", "/drives/J1", {"status": "Closed", "openings": 3})
    client.db.job_stats.insert_one({"_id": "run-id-1", "job_key": "J1", "job_id": "J1"})
    client.db.analyses.insert_one({"_id": "run-id-1", "job_id": "J1", "status": "saved"})
    saved_job = client.db.jobs.find_one({"_id": "J1"})
    saved_roster = list(client.db.applications.find({"job_key": "J1"}))
    params = {"confirm": True}

    call(client, "DELETE", "/drives/J1", params=params, status=403)
    call(client, "DELETE", "/drives/J1", headers=client.admin, status=400)
    result = call(client, "DELETE", "/drives/j1", params=params, headers=client.admin)
    assert result == {"job_id": "J1", "interview_applications_deleted": 1}

    reset = call(client, "GET", "/drives/J1")
    assert reset["status"] == "Active" and reset["openings"] is None
    assert reset["hiring_outcome"] == "No hires yet" and reset["hired"] == 0
    assert reset["active_applications"] == 0 and reset["applications"] == []
    assert call(client, "GET", "/drives/J1/rounds")["items"] == []
    assert client.db.interview_drives.find_one({"_id": "J1"}) is None
    assert [a["job_id"] for a in call(client, "GET", "/students/S1")["applications"]] == ["J2"]
    assert [a["job_id"] for a in daily(client)["items"]] == ["J2"]
    assert client.db.jobs.find_one({"_id": "J1"}) == saved_job
    assert list(client.db.applications.find({"job_key": "J1"})) == saved_roster
    assert client.db.job_stats.find_one({"_id": "run-id-1"}) is not None
    assert client.db.analyses.find_one({"_id": "run-id-1"}) is not None
    assert call(client, "GET", "/drives/J1/candidates")["total"] == 1
    assert call(client, "DELETE", "/drives/J1", params=params, headers=client.admin)["interview_applications_deleted"] == 0
    assert schedule(client)["items"][0]["status"] == "Scheduled"


def test_delete_student_removes_job_candidates_and_interviews_in_every_drive(client):
    student(client)
    student(client, "S2")
    drive(client)
    drive(client, "J2")
    schedule(client)
    schedule(client, "J2", sids=["S1", "S2"])
    assert client.post("/api/v1/students/merge", json={"keep_id": "S1", "merge_id": "S2"}).status_code == 200
    params = {"confirm": True}
    assert client.delete("/api/v1/students/S1", params=params).status_code == 403
    assert client.delete("/api/v1/students/S1", headers=client.admin).status_code == 400
    response = client.delete("/api/v1/students/S1", params=params, headers=client.admin)
    assert response.status_code == 200, response.text
    assert response.json()["interview_applications_deleted"] == 3
    assert call(client, "GET", "/funnel")["active_applications"] == 0
    assert daily(client)["totals"]["unique_students"] == 0
    assert all(d["active_applications"] == 0 for d in call(client, "GET", "/drives"))
    for jid in ("J1", "J2"):
        assert call(client, "GET", f"/drives/{jid}/candidates")["items"] == []
        assert client.get(f"/api/v1/jobs/{jid}/candidates").json()["items"] == []
    for sid in ("S1", "S2"):
        call(client, "GET", f"/students/{sid}", status=404)


def grid_edit(app, rounds=None, **changes):
    return {
        "application_id": app["id"], "revision": app["revision"],
        "rounds": [{"attempt_id": app["rounds"][label]["id"], "status": status}
                   for label, status in (rounds or {}).items()], **changes,
    }


def test_application_grid_updates_rounds_and_outcomes_together(client):
    student(client)
    student(client, "S2", "Zara Rao")
    client.db.students.update_one({"_id": "S1"}, {"$set": {"mobile": "9000000001"}})
    drive(client)
    schedule(client, date=YESTERDAY)
    update(client, daily(client, scheduled_date=YESTERDAY)["items"][0], attendance="Postponed")
    schedule(client, sids=["S1", "S2"])
    tr1 = next(row for row in daily(client)["items"] if row["student_id"] == "S1")
    update(client, tr1, attendance="Attended", result="Selected for next round", next_round="TR2")
    schedule(client, round_name="TR2")
    path = "/drives/J1/applications"
    current, other = call(client, "GET", "/drives/J1", headers=client.reviewer)["applications"]
    assert current["student_id"] == "S1" and current["mobile"] == "9000000001"
    assert list(current["rounds"]) == ["TR1", "TR2"]
    assert current["rounds"]["TR1"]["id"] == tr1["id"]
    payload = {"items": [
        grid_edit(current, {"TR1": "On hold", "TR2": "Selected"}, final_outcome="Hired"),
        grid_edit(other, {"TR1": "Rejected"}),
    ]}
    call(client, "PUT", path, payload, headers=client.reviewer, status=403)
    assert [r["status"] for r in call(client, "PUT", path, payload)["items"]] == [200, 200]
    summary = call(client, "GET", "/drives/J1")
    assert (summary["hired"], summary["not_hired"]) == (1, 1)
    assert summary["applications"][0]["revision"] == current["revision"] + 1
    assert summary["applications"][0]["rounds"]["TR2"]["next_round"] == "MR"
    assert daily(client, round="TR1")["totals"]["results"]["Rejected"] == 1
    assert call(client, "GET", "/funnel")["active_applications"] == 0
    history = call(client, "GET", "/students/S1")["applications"][0]
    assert [a["attendance"] for a in history["attempts"]] == ["Attended", "Attended", "Postponed"]
    assert history["outcome_history"][-1]["by"] == COORDINATOR
    audit = call(client, "GET", f"/applications/{current['id']}/attempts/{tr1['id']}")["audit"]
    assert audit[-1]["by"] == COORDINATOR and audit[-1]["changes"]["result"]["to"] == "On hold"


def test_application_grid_preserves_valid_rows_and_rejects_stale_or_inconsistent_updates(client):
    student(client)
    student(client, "S2", "Zara Rao")
    drive(client)
    drive(client, "J2")
    schedule(client, date=YESTERDAY)
    old = daily(client, scheduled_date=YESTERDAY)["items"][0]
    update(client, old, attendance="Postponed")
    schedule(client, sids=["S1", "S2"])
    schedule(client, "J2")
    path = "/drives/J1/applications"
    current, other = call(client, "GET", "/drives/J1")["applications"]
    unrelated = call(client, "GET", "/drives/J2")["applications"][0]
    results = call(client, "PUT", path, {"items": [
        grid_edit(current, {"TR1": "Rejected"}, final_outcome="Hired"),
        grid_edit(other, {"TR1": "On hold"}),
        grid_edit(unrelated, {"TR1": "Cancelled"}),
    ]})["items"]
    assert [r["status"] for r in results] == [422, 200, 404]
    after = call(client, "GET", "/drives/J1")["applications"]
    assert after[0]["revision"] == current["revision"] and after[0]["rounds"]["TR1"]["attendance"] == "Scheduled"
    assert after[1]["rounds"]["TR1"]["result"] == "On hold"
    assert call(client, "GET", "/drives/J2")["applications"][0]["rounds"]["TR1"]["attendance"] == "Scheduled"
    invalid = grid_edit(current, rounds={"TR1": "Selected"})
    invalid["rounds"][0]["attempt_id"] = old["id"]
    assert call(client, "PUT", path, {"items": [invalid]})["items"][0]["status"] == 422
    assert call(client, "PUT", path, {"items": [grid_edit(current, {"TR1": "Selected"})]})["items"][0]["status"] == 200
    assert call(client, "PUT", path, {"items": [grid_edit(current, {"TR1": "Cancelled"})]})["items"][0]["status"] == 409
    assert call(client, "GET", "/funnel")["statuses"] == {"Awaiting scheduling": 1, "On hold": 1, "Scheduled": 1}


def test_application_grid_keeps_final_round_selection_and_logs_outcome_corrections(client):
    student(client)
    drive(client)
    call(client, "PUT", "/drives/J1/round-sequence", {"rounds": ["MR"]})
    schedule(client, round_name="MR")
    app = call(client, "GET", "/drives/J1")["applications"][0]
    path = "/drives/J1/applications"
    assert call(client, "PUT", path, {"items": [
        grid_edit(app, {"MR": "Selected"}, final_outcome="Hired"),
    ]})["items"][0]["status"] == 200
    hired = call(client, "GET", "/drives/J1")["applications"][0]
    assert hired["rounds"]["MR"]["result"] == "Selected" and hired["rounds"]["MR"]["next_round"] is None
    assert call(client, "PUT", path, {"items": [grid_edit(hired, {"MR": "Rejected"})]})["items"][0]["status"] == 200
    rejected = call(client, "GET", "/drives/J1")["applications"][0]
    assert rejected["final_outcome"] == "Not hired" and rejected["decision"] is None
    assert call(client, "PUT", path, {"items": [grid_edit(rejected, {"MR": "Selected"})]})["items"][0]["status"] == 200
    student_app = call(client, "GET", "/students/S1")["applications"][0]
    assert student_app["final_outcome"] == "Pending" and student_app["decision"] is None
    assert [(event["from"], event["outcome"]) for event in student_app["outcome_history"]] == [
        ("Pending", "Hired"), ("Hired", "Not hired"),
    ]
    assert call(client, "GET", "/funnel")["statuses"] == {"Awaiting follow-up": 1}


@pytest.mark.parametrize("already_rejected", [False, True])
def test_rejection_clears_only_later_rounds_and_reverses_hire(client, already_rejected):
    student(client)
    drive(client)
    path = "/drives/J1"
    call(client, "PUT", path + "/round-sequence", {"rounds": ["HR", "TR1", "FINAL"]})
    schedule(client, round_name="HR", date=YESTERDAY)
    update(client, daily(client, round="HR", scheduled_date=YESTERDAY)["items"][0], attendance="Attended",
           result="Selected for next round", next_round="TR1")
    schedule(client, date=YESTERDAY)
    tr1 = daily(client, round="TR1", scheduled_date=YESTERDAY)["items"][0]
    update(client, tr1, attendance="Attended", result="Selected for next round", next_round="FINAL")
    schedule(client, round_name="FINAL", date=YESTERDAY)
    update(client, daily(client, round="FINAL", scheduled_date=YESTERDAY)["items"][0], attendance="Postponed")
    schedule(client, round_name="FINAL")
    update(client, daily(client, round="FINAL", scheduled_date=TODAY)["items"][0], attendance="Attended", result="Selected")
    outcome(client, call(client, "GET", path)["applications"][0], "Hired")

    app = call(client, "GET", path)["applications"][0]
    if already_rejected:
        client.db.interview_applications.update_one({"_id": app["id"], "attempts.id": tr1["id"]}, {
            "$set": {"attempts.$.result": "Rejected", "attempts.$.next_round": None},
        })
    # A later edit cannot reactivate a round cleared by the rejection in this batch.
    payload = {"items": [grid_edit(app, {"FINAL": "Cancelled", "TR1": "Rejected"})]}
    assert call(client, "PUT", path + "/applications", payload)["items"][0]["status"] == 200
    assert call(client, "PUT", path + "/applications", payload)["items"][0]["status"] == 409
    report = call(client, "GET", path)
    assert (report["hired"], report["not_hired"], report["remaining_openings"]) == (0, 1, 3)
    updated = report["applications"][0]
    assert updated["current_round"] == "TR1" and updated["final_outcome"] == "Not hired"
    assert list(updated["rounds"]) == ["HR", "TR1"]
    assert updated["rounds"]["TR1"]["result"] == "Rejected"
    assert not daily(client, round="FINAL")["items"]
    assert not daily(client, scheduled_date=TODAY)["items"]
    profile = call(client, "GET", "/students/S1")["applications"][0]
    assert [attempt["round"] for attempt in profile["attempts"]] == ["TR1", "HR"]
    assert profile["outcome_history"][-1]["from"] == "Hired"
    assert profile["outcome_history"][-1]["outcome"] == "Not hired"
    detail = call(client, "GET", f"/applications/{app['id']}/attempts/{tr1['id']}")
    assert detail["audit"][-1]["changes"]["later_rounds"] == {"from": "Final Round", "to": "Cleared"}
    archive = client.db.interview_applications.find_one({"_id": app["id"]})["cleared_attempts"]
    assert [attempt["attendance"] for attempt in archive[0]["attempts"]] == ["Postponed", "Attended"]
    assert archive[0]["attempts"][-1]["result"] == "Selected"

    update(client, tr1, attendance="Attended", result="Selected for next round", next_round="FINAL")
    assert call(client, "GET", "/funnel")["statuses"] == {"Awaiting scheduling": 1}
    schedule(client, round_name="FINAL")
    assert len(daily(client, round="FINAL")["items"]) == 1


def test_drive_specific_round_order_drives_scheduling_grid_and_reports(client):
    student(client)
    drive(client)
    drive(client, "J2")
    options = call(client, "GET", "/round-options")
    assert len(options) == 16
    assert {"id": "BEHAVIORAL", "label": "Behavioral / Culture Fit Round"} in options
    assert call(client, "GET", "/drives/J2")["rounds"] == ["TR1", "TR2", "MR"]
    path = "/drives/J1/round-sequence"
    sequence = {"rounds": ["Assessment", "HR Round", "Technical Round 1", "Final Round"]}
    call(client, "PUT", path, sequence, headers=client.reviewer, status=403)
    call(client, "PUT", path, {"rounds": ["TR1", "Technical Round 1"]}, status=422)
    call(client, "PUT", path, {"rounds": ["Made Up Round"]}, status=422)
    assert call(client, "PUT", path, sequence)["rounds"] == ["ASSESSMENT", "HR", "TR1", "FINAL"]
    assert call(client, "GET", "/drives/J2/candidates")["items"][0]["schedulable_rounds"] == ["TR1"]
    assert call(client, "GET", "/drives/J1/candidates")["items"][0]["schedulable_rounds"] == ["ASSESSMENT"]
    schedule(client, round_name="MR", status=422)
    schedule(client, round_name="Assessment")
    app = call(client, "GET", "/drives/J1")["applications"][0]
    grid = "/drives/J1/applications"
    assert call(client, "PUT", grid, {"items": [grid_edit(app, {"ASSESSMENT": "Selected"})]})["items"][0]["status"] == 200
    candidate = call(client, "GET", "/drives/J1/candidates")["items"][0]
    assert candidate["schedulable_rounds"] == ["HR"]
    schedule(client, round_name="Technical Round 1", status=409)
    schedule(client, round_name="HR Round")
    hr = daily(client, round="HR Round")["items"][0]
    assert hr["round_label"] == "HR Round"
    updated = update(client, hr, attendance="Attended", result="Selected for next round", next_round="Technical Round 1")
    assert updated["next_round_options"] == ["TR1"]
    assert updated["next_round_label"] == "Technical Round 1"
    schedule(client, round_name="TR1")
    assert [group["round"] for group in call(client, "GET", "/drives/J1/rounds")["groups"]] == ["ASSESSMENT", "HR", "TR1"]


def test_round_configuration_protects_interview_history_and_pending_next_rounds(client):
    student(client)
    drive(client)
    path = "/drives/J1/round-sequence"
    call(client, "PUT", path, {"rounds": ["TR1", "HR", "TR2", "MR"]})
    schedule(client)
    row = daily(client)["items"][0]
    update(client, row, attendance="Attended", result="Selected for next round", next_round="HR")
    call(client, "PUT", path, {"rounds": ["HR", "TR2", "MR"]}, status=409)
    call(client, "PUT", path, {"rounds": ["TR1", "TR2", "MR"]}, status=409)
    call(client, "PUT", path, {"rounds": ["HR", "TR1", "TR2", "MR"]}, status=409)
    assert call(client, "PUT", path, {"rounds": ["TR1", "HR", "FINAL"]})["rounds"] == ["TR1", "HR", "FINAL"]
    schedule(client, round_name="HR")
    call(client, "PUT", path, {"rounds": ["HR", "TR1", "FINAL"]}, status=409)
    assert call(client, "GET", "/drives/J1")["rounds"] == ["TR1", "HR", "FINAL"]
    call(client, "DELETE", "/drives/J1", params={"confirm": True}, headers=client.admin)
    assert call(client, "GET", "/drives/J1")["rounds"] == ["TR1", "TR2", "MR"]
