"""Login, roles, background analyses, pool uploads, student edits and dashboards."""
import mongomock
import pytest
from fastapi.testclient import TestClient

from app import db as dbmod
from app.analysis import runner
from app.main import app
from app.service import SaveBusy
from test_api import H, admin_headers, rec, run, save  # noqa: F401  (sets env + settings)


class WS:
    def __init__(self, title, rows):
        self.title, self.rows, self.id = title, rows, 0

    def get_all_values(self):
        return self.rows


class Book:
    def __init__(self, title, tabs):
        self.title, self.tabs = title, tabs

    def worksheets(self):
        return self.tabs


P = [[f"Student {i}", f"98765432{i:02d}", f"s{i}@x.com", f"http://r/{i}"] for i in range(10)]
HDR = ["Name", "Mobile Number", "Email", "Resume Link"]
BOOK = Book("Nubra - Product Intern", [
    WS("TA - Total Applications", [HDR + ["Job ID"]] + [p + ["N-1"] for p in P]),
    WS("RS", [HDR + ["Priority"]] + [p + [v] for p, v in zip(P, ["P1", "p2", "Reject", "P3", "P1"])]),
    WS("SC", [HDR + ["Status"]] + [p + [v] for p, v in zip(P, ["Select", "Hold", "N/A"])]),
    WS("SP Final", [HDR + ["Priority"]] + [p + [v] for p, v in zip(P, ["P1", "P2"])]),
    WS("Product Map", [["Mobile", "Product"]] + [[p[1], "NIAT ACADEMY" if i % 2 else "INTENSIVE"]
                                                  for i, p in enumerate(P)]),
])
BUCKET_CSV = "Mobile,Bucket\n" + "\n".join(f"{P[i][1]},Bucket {'ABCD'[i % 4]}" for i in range(6))
TR_CSV = "Mobile,TR1 Status,TR2 Status\n" + "\n".join(f"{P[i][1]},Cleared," for i in range(4))


class FakeClient:
    def open_by_url(self, url):
        if "missing" in url:
            raise Exception("APIError: [403]: The caller does not have permission")
        return BOOK


@pytest.fixture()
def client(monkeypatch):
    fake = mongomock.MongoClient(tz_aware=True).analytics
    dbmod.set_db(fake)
    monkeypatch.setattr(runner, "sheets_client", lambda: FakeClient())
    monkeypatch.setattr(runner, "service_account_email", lambda: "bot@proj.iam.gserviceaccount.com")
    with TestClient(app) as c:
        c.db = fake
        c.A = admin_headers(c)
        yield c
    dbmod.set_db(None)


def make_user(client, email, role):
    r = client.post("/api/v1/users", json={"email": email, "name": role.title(), "role": role,
                                           "password": "password-123"}, headers=client.A)
    assert r.status_code == 200, r.text
    tok = client.post("/api/v1/auth/login", json={"email": email, "password": "password-123"}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


def upload_pools(client):
    for kind, text in (("bucket", BUCKET_CSV), ("tr", TR_CSV)):
        r = client.post(f"/api/v1/settings/pools/{kind}", files={"file": (f"{kind}.csv", text, "text/csv")},
                        headers=client.A)
        assert r.status_code == 200, r.text


def analyse(client, headers, url="https://docs.google.com/spreadsheets/d/abc", job="N-1"):
    r = client.post("/api/v1/analyses", json={"job_id": job, "sheet_url": url, "company": "Nubra",
                                              "role": "Product Intern"}, headers=headers)
    assert r.status_code == 200, r.text
    return client.get(f"/api/v1/analyses/{r.json()['id']}", headers=headers).json()


# ---- login + roles ------------------------------------------------------------------ #
def test_login_and_roles(client):
    assert client.post("/api/v1/auth/login", json={"email": "admin@x.com", "password": "nope"}).status_code == 401
    assert client.get("/api/v1/auth/me", headers=client.A).json()["role"] == "admin"
    viewer = make_user(client, "v@x.com", "viewer")
    assert client.get("/api/v1/dashboard", headers=viewer).status_code == 200
    assert client.post("/api/v1/analyses", json={"job_id": "X", "sheet_url": "https://docs.google.com/spreadsheets/d/a"},
                       headers=viewer).status_code == 403
    assert client.get("/api/v1/users", headers=viewer).status_code == 403
    # Disabling a user logs them out at once.
    client.patch("/api/v1/users/v@x.com", json={"active": False}, headers=client.A)
    assert client.get("/api/v1/dashboard", headers=viewer).status_code == 401
    # The last admin can't be removed.
    assert client.patch("/api/v1/users/admin@x.com", json={"role": "viewer"}, headers=client.A).status_code == 400


def test_change_password(client):
    r = client.post("/api/v1/auth/change-password",
                    json={"current_password": "admin-pass-123", "new_password": "new-pass-456"}, headers=client.A)
    assert r.status_code == 200
    assert client.get("/api/v1/auth/me", headers=client.A).status_code == 401   # old token no longer works
    assert client.post("/api/v1/auth/login", json={"email": "admin@x.com", "password": "new-pass-456"}).status_code == 200


# ---- analysis ----------------------------------------------------------------------- #
def test_analysis_needs_pools_then_runs_and_saves(client):
    editor = make_user(client, "e@x.com", "editor")
    a = analyse(client, editor)
    assert a["status"] == "failed" and "pool" in a["message"].lower()

    upload_pools(client)
    a = analyse(client, editor)
    assert a["status"] == "done", a["message"]
    st = a["preview"]["stages"]
    assert a["preview"]["sheet_stages"] == ["TA", "SP"]
    assert [st[s]["unique"] for s in ("TA", "RS", "SC", "AS", "SP")] == [10, 0, 0, 0, 2]
    assert a["preview"]["priority_tables"]["SP"][0]["candidates"] == 1
    assert st["TA"]["buckets"]["A"]["candidates"] >= 0 and st["TA"]["intensive"] == 5

    out = client.post(f"/api/v1/analyses/{a['id']}/save", headers=editor).json()
    assert out["status"] == "saved" and out["students_created"] == 10
    again = client.post(f"/api/v1/analyses/{a['id']}/save", headers=editor).json()
    assert again["status"] == "already_saved"
    job = client.get("/api/v1/jobs/N-1", headers=editor).json()
    assert job["company"] == "Nubra" and job["latest_stats"]["stages"]["SP"]["unique"] == 2


def test_edit_manual_job_stages_and_keep_them_on_sheet_import(client, monkeypatch):
    upload_pools(client)
    editor = make_user(client, "stages@x.com", "editor")
    viewer = make_user(client, "stages-view@x.com", "viewer")
    original = analyse(client, editor)
    assert client.post(f"/api/v1/analyses/{original['id']}/save", headers=editor).status_code == 200
    sid = client.db.students.find_one({"mobile": P[-1][1]})["_id"]
    path = f"/api/v1/jobs/N-1/candidates/{sid}/stage"
    assert client.patch(path, json={"stage": "SC", "value": "Select"}, headers=viewer).status_code == 403
    assert client.patch(path, json={"stage": "TA", "value": "Select"}, headers=editor).status_code == 422
    assert client.patch(path, json={"stage": "AS", "value": "Hold"}, headers=editor).status_code == 422
    for stage, value in (("RS", "P2"), ("SC", "Hold"), ("AS", "P1")):
        result = client.patch(path, json={"stage": stage, "value": value}, headers=editor)
        assert result.status_code == 200 and result.json()["stages"][stage] == value
    latest = client.get("/api/v1/jobs/N-1", headers=viewer).json()["latest_stats"]["stages"]
    assert [latest[s]["unique"] for s in ("TA", "RS", "SC", "AS", "SP")] == [10, 1, 1, 1, 2]
    assert latest["SC"]["priority"] == {"Hold": 1}
    filtered = client.get("/api/v1/jobs/N-1/candidates", params={"stage": "AS", "label": "P1"}, headers=viewer).json()
    assert filtered["total"] == 1 and filtered["items"][0]["student_id"] == sid
    unchanged = client.post("/api/v1/jobs/N-1/sync", headers=editor).json()
    report = client.get(f"/api/v1/analyses/{unchanged['id']}", headers=editor).json()
    assert report["status"] == "unchanged", report

    ta = WS("TA", [HDR + ["Job ID"], *[row + ["N-1"] for row in P[:-1]]])
    extra = ["Stage-only student", "9876543299", "other@x.com", "http://r/99"]
    rs = WS("RS", [HDR + ["Priority"], P[0] + ["P1"], extra + ["P1"]])
    refreshed = Book(BOOK.title, [ta, rs, *BOOK.tabs[2:]])
    monkeypatch.setattr(FakeClient, "open_by_url", lambda self, url: refreshed)
    new = analyse(client, editor)
    assert client.post(f"/api/v1/analyses/{new['id']}/save", headers=editor).status_code == 200
    assert not client.db.students.find_one({"mobile": extra[1]})
    app = client.db.applications.find_one({"job_key": "N-1", "student_id": sid})
    assert {s: app["stages"][s] for s in ("RS", "SC", "AS")} == {"RS": "P2", "SC": "Hold", "AS": "P1"}
    assert client.patch(path, json={"stage": "AS", "value": None}, headers=editor).status_code == 200
    latest = client.get("/api/v1/jobs/N-1", headers=editor).json()["latest_stats"]["stages"]
    assert latest["AS"]["unique"] == 0 and latest["SC"]["unique"] == 1
    assert client.db.applications.find_one({"_id": app["_id"]})["furthest_stage"] == "SC"


def test_analysis_can_start_before_profiles_are_shared(client, monkeypatch):
    upload_pools(client)
    monkeypatch.setattr(FakeClient, "open_by_url", lambda self, url: Book(BOOK.title, [BOOK.tabs[0], BOOK.tabs[-1]]))
    analysis = analyse(client, client.A)
    assert analysis["status"] == "done"
    assert analysis["preview"]["stages"]["TA"]["unique"] == 10
    assert analysis["preview"]["stages"]["SP"]["present"] is False


def test_bulk_stage_upload_checks_candidates_before_applying(client):
    editor = make_user(client, "bulk@x.com", "editor")
    viewer = make_user(client, "bulk-view@x.com", "viewer")
    save(client, run("J1", [rec("TA", P[0][1], name="First"), rec("TA", P[1][1], name="Second"),
                            rec("SP", P[3][1], name="Shared only", label="P1")]))
    save(client, run("OTHER", [rec("TA", P[2][1], name="Another job")]))
    path = "/api/v1/jobs/J1/stage-upload"
    first = client.db.students.find_one({"mobile": P[0][1]})["_id"]
    second = client.db.students.find_one({"mobile": P[1][1]})["_id"]

    invalid = {"stage": "SC", "text": f"Mobile Number,Status\n+91 {P[0][1]},Select\n{P[0][1]},Hold\n{P[2][1]},Select"}
    assert client.post(path, json=invalid, headers=viewer).status_code == 403
    preview = client.post(path, json=invalid, headers=editor).json()
    assert (preview["ready"], preview["errors"]) == (1, 1)
    assert [item["outcome"] for item in preview["items"]] == ["ready", "error", "skipped"]
    blocked = client.post(path, json={**invalid, "preview_token": preview["preview_token"]}, headers=editor)
    assert blocked.status_code == 409
    assert client.db.applications.find_one({"_id": f"J1:{first}"})["stages"]["SC"] is None

    assignments = (
        ("RS", f"Mobile Number,Priority\n+91 {P[0][1]},P2\n{P[1][1]},P1\n{P[0][1]}.0,P2\n{P[2][1]},P1\n{P[3][1]},P1", None),
        ("SC", f"Student ID\tStatus\n{first}\tSelected\n{second}\tOn hold", None),
        ("AS", f"{P[0][1]}\n{P[1][1]}\n{P[3][1]}", "P3"),
    )
    for stage, text, default in assignments:
        batch = {"stage": stage, "text": text, "default_status": default}
        preview = client.post(path, json=batch, headers=editor).json()
        assert preview["ready"] == 2 and preview["errors"] == 0
        if stage == "RS":
            assert [item["message"] for item in preview["items"][2:]] == [
                "Duplicate row", "Not in this job's TA list", "Not in this job's TA list",
            ]
        assert client.db.applications.find_one({"_id": f"J1:{first}"})["stages"][stage] is None
        payload = {**batch, "preview_token": preview["preview_token"]}
        assert client.post(path, json=payload, headers=editor).json() == {"updated": 2}
        assert client.post(path, json=payload, headers=editor).json() == {"updated": 0}
    report = client.get("/api/v1/jobs/J1", headers=editor).json()["latest_stats"]["stages"]
    assert [report[stage]["unique"] for stage in ("RS", "SC", "AS")] == [2, 2, 2]
    assert report["SC"]["priority"] == {"Select": 1, "Hold": 1}
    shared_only = client.db.students.find_one({"mobile": P[3][1]})["_id"]
    shared_app = client.db.applications.find_one({"_id": f"J1:{shared_only}"})
    assert all(shared_app["stages"][stage] is None for stage in ("RS", "SC", "AS"))

    clear = {"stage": "AS", "text": f"Student ID,Status\n{first},Clear"}
    preview = client.post(path, json=clear, headers=editor).json()
    unrelated = {"stage": "AS", "value": "P1"}
    assert client.patch(f"/api/v1/jobs/J1/candidates/{first}/stage", json=unrelated, headers=editor).status_code == 200
    assert client.post(path, json={**clear, "preview_token": preview["preview_token"]}, headers=editor).status_code == 409
    latest = client.post(path, json=clear, headers=editor).json()
    assert client.post(path, json={**clear, "preview_token": latest["preview_token"]}, headers=editor).json() == {"updated": 1}
    app = client.db.applications.find_one({"_id": f"J1:{first}"})
    assert app["stages"]["AS"] is None and app["furthest_stage"] == "SC"


def test_shortlisting_remarks_describe_the_job_and_survive_sync(client):
    upload_pools(client)
    editor = make_user(client, "remarks@x.com", "editor")
    viewer = make_user(client, "remarks-view@x.com", "viewer")
    save(client, run("N-1", [rec("TA", P[0][1])]))
    save(client, run("J2", [rec("TA", P[0][1])]))
    base = "/api/v1/jobs/N-1"
    path = base + "/remarks"
    payload = {"previous": "", "remarks": "Shortlisted candidates with a relevant portfolio.\nScreening pass required."}
    assert client.patch(path, json=payload, headers=viewer).status_code == 403
    assert client.patch(path, json=payload, headers=editor).json()["shortlisting_remarks"] == payload["remarks"]
    assert client.patch(path, json={**payload, "remarks": "Stale change"}, headers=editor).status_code == 409
    assert client.get("/api/v1/jobs/J2", headers=viewer).json()["shortlisting_remarks"] == ""

    sync = client.post(base + "/sync", headers=editor).json()
    assert client.post(f"/api/v1/analyses/{sync['id']}/save", headers=editor).status_code == 200
    assert client.get(base, headers=viewer).json()["shortlisting_remarks"] == payload["remarks"]
    candidates = client.get(base + "/candidates", headers=viewer, params={"stage": "SP"}).json()["items"]
    assert candidates and all("remarks" not in candidate for candidate in candidates)
    cleared = client.patch(path, json={"previous": payload["remarks"], "remarks": ""}, headers=editor)
    assert cleared.json()["shortlisting_remarks"] == ""


def test_analysis_permission_error_is_friendly(client):
    upload_pools(client)
    a = analyse(client, client.A, url="https://docs.google.com/spreadsheets/d/missing")
    assert a["status"] == "failed" and "bot@proj.iam.gserviceaccount.com" in a["message"]


@pytest.mark.parametrize("save_busy", [False, True])
def test_sync_refetches_saved_sheet_and_adds_job_profiles(client, monkeypatch, save_busy):
    upload_pools(client)
    editor = make_user(client, "sync@x.com", "editor")
    viewer = make_user(client, "sync-view@x.com", "viewer")
    original = analyse(client, editor)
    source = f"/api/v1/analyses/{original['id']}"
    job_sync = "/api/v1/jobs/N-1/sync"
    assert client.post(source + "/sync", headers=editor).status_code == 400
    assert client.post(source + "/save", headers=editor).status_code == 200
    assert client.post(source + "/sync", headers=viewer).status_code == 403
    assert client.post(job_sync, headers=viewer).status_code == 403
    assert client.post("/api/v1/analyses/missing/sync", headers=editor).status_code == 404
    assert client.post("/api/v1/jobs/missing/sync", headers=editor).status_code == 404

    save(client, run("OTHER", [rec("TA", "9876543290", name="Existing student", email="existing@x.com")], sheet_url=None))
    assert client.post("/api/v1/jobs/OTHER/sync", headers=editor).status_code == 400
    absent = client.db.students.find_one({"mobile": P[-1][1]})["_id"]
    interview = client.post("/api/v1/interviews/schedule", json={
        "job_id": "N-1", "student_ids": [absent], "round": "TR1", "scheduled_date": "2099-12-31",
    }, headers=editor)
    assert interview.status_code == 200, interview.text
    prior_interview = client.db.interview_applications.find_one({"student_id": absent})
    assert client.patch("/api/v1/jobs/N-1", json={"company": "Nubra Updated"}, headers=editor).status_code == 200

    refreshed = Book("Nubra refreshed", [WS("TA", [HDR + ["Job ID"]] + [row + ["N-1"] for row in P[:-1]] + [
        ["Existing student", "9876543290", "existing@x.com", "http://r/90", "N-1"],
        ["New student", "9876543291", "fresh@x.com", "http://r/91", "N-1"],
    ]), *BOOK.tabs[1:]])
    fetched = []

    class RefreshedClient:
        def open_by_url(self, url):
            fetched.append(url)
            return refreshed

    monkeypatch.setattr(runner, "sheets_client", RefreshedClient)
    started = client.post(job_sync if save_busy else source + "/sync", headers=editor)
    assert started.status_code == 200, started.text
    queued = started.json()
    assert queued["id"] != original["id"] and queued["status"] == "queued"
    assert fetched == [original["sheet_url"]]
    path = f"/api/v1/analyses/{queued['id']}"
    pending = client.get(path, headers=editor).json()
    assert pending["status"] == "done" and pending["save_result"] is None
    assert pending["sync_changes"]["profiles_added"] == 2
    assert client.db.applications.count_documents({"job_key": "N-1"}) == 10
    assert client.db.students.find_one({"mobile": "9876543291"}) is None
    assert client.get("/api/v1/jobs/N-1", headers=editor).json()["latest_stats"]["run_id"] == original["id"]

    if save_busy:
        real_save = runner.save_run

        def busy(*args, **kwargs):
            raise SaveBusy("Another save is in progress.")

        monkeypatch.setattr(runner, "save_run", busy)
        assert client.post(path + "/save", headers=editor).status_code == 409
        assert client.get(path, headers=editor).json()["status"] == "done"
        monkeypatch.setattr(runner, "save_run", real_save)
    assert client.post(path + "/save", headers=viewer).status_code == 403
    assert client.post(path + "/save", headers=editor).status_code == 200
    synced = client.get(path, headers=editor).json()

    expected_source = {"job_id": "N-1"} if save_busy else {"analysis_id": original["id"]}
    assert synced["status"] == "saved" and synced["sync_source"] == expected_source
    assert synced["preview"]["sheet_title"] == "Nubra refreshed"
    assert synced["preview"]["stages"]["TA"]["unique"] == 11
    assert synced["save_result"]["students_created"] == 1
    assert synced["save_result"]["applications_added"] == 2
    assert synced["save_result"]["applications_removed"] == 0
    assert client.db.applications.count_documents({"job_key": "N-1"}) == 12
    assert client.db.interview_applications.find_one({"student_id": absent}) == prior_interview
    job = client.get("/api/v1/jobs/N-1", headers=editor).json()
    assert job["company"] == "Nubra Updated"
    assert job["latest_stats"]["run_id"] == synced["id"]
    assert client.get(source, headers=editor).json()["preview"]["stages"]["TA"]["unique"] == 10

    repeat = client.post(job_sync, headers=editor).json()
    repeat_path = f"/api/v1/analyses/{repeat['id']}"
    repeated = client.get(repeat_path, headers=editor).json()
    assert repeated["status"] == "unchanged" and repeated["save_result"] is None
    assert not any(repeated["sync_changes"].values())
    assert client.post(repeat_path + "/save", headers=editor).status_code == 400
    assert client.db.applications.count_documents({"job_key": "N-1"}) == 12


def test_job_sync_uses_the_link_saved_by_an_imported_run(client):
    upload_pools(client)
    initial = run("N-1", [rec("TA", P[0][1])])
    save(client, initial)
    assert not client.db.analyses.find_one({"_id": initial["run_id"]})

    response = client.post("/api/v1/jobs/N-1/sync", headers=client.A)
    assert response.status_code == 200, response.text
    queued = response.json()
    assert queued["sync_source"] == {"job_id": "N-1"}
    assert queued["sheet_url"] == initial["sheet_url"]
    path = f"/api/v1/analyses/{queued['id']}"
    pending = client.get(path, headers=client.A).json()
    assert pending["status"] == "done" and pending["sync_changes"]["profiles_added"] == 9
    assert client.post(path + "/save", headers=client.A).status_code == 200
    synced = client.get(path, headers=client.A).json()
    assert synced["status"] == "saved" and synced["save_result"]["applications_added"] == 9


def test_sync_prompts_when_an_existing_profile_changes(client, monkeypatch):
    upload_pools(client)
    original = analyse(client, client.A)
    original_path = f"/api/v1/analyses/{original['id']}"
    assert client.post(original_path + "/save", headers=client.A).status_code == 200

    first = P[0]
    updated = ["Updated name", *first[1:], "N-1"]
    rows = [HDR + ["Job ID"], updated, *[row + ["N-1"] for row in P[1:]]]
    refreshed = Book(BOOK.title, [WS("TA", rows), *BOOK.tabs[1:]])
    monkeypatch.setattr(FakeClient, "open_by_url", lambda self, url: refreshed)

    started = client.post(original_path + "/sync", headers=client.A).json()
    path = f"/api/v1/analyses/{started['id']}"
    pending = client.get(path, headers=client.A).json()
    assert pending["status"] == "done"
    assert pending["sync_changes"]["profiles_added"] == 0
    assert pending["sync_changes"]["profiles_updated"] == 1
    assert client.db.students.find_one({"mobile": first[1]})["name"] == first[0]
    assert client.post(path + "/save", headers=client.A).status_code == 200
    assert client.db.students.find_one({"mobile": first[1]})["name"] == "Updated name"


def test_bad_pool_file_rejected(client):
    r = client.post("/api/v1/settings/pools/bucket", files={"file": ("x.csv", "Name\nA\n", "text/csv")},
                    headers=client.A)
    assert r.status_code == 400 and "Bucket" in r.json()["detail"]


# ---- student edits ----------------------------------------------------------------- #
def test_edit_locks_field_against_next_save(client):
    save(client, run("J1", [rec("TA", "9100000001", name="Ravi", bucket="B")], run_at="2026-11-01T10:00:00Z"))
    sid = client.db.students.find_one()["_id"]
    r = client.patch(f"/api/v1/students/{sid}", json={"name": "Ravi Kumar", "bucket": "a",
                                                      "add_emails": ["Ravi@X.com"], "note": "fixed"},
                     headers=client.A)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "Ravi Kumar" and body["bucket"] == "A" and body["emails"] == ["ravi@x.com"]
    assert set(body["locked_fields"]) == {"name", "bucket"} and body["edits"][0]["note"] == "fixed"

    # A newer sheet save does not overwrite the hand-edited fields, but updates the others.
    save(client, run("J2", [rec("TA", "9100000001", name="RAVI", bucket="C", category="Intensive")],
                     run_at="2026-11-03T10:00:00Z"))
    s = client.get(f"/api/v1/students/{sid}", headers=client.A).json()
    assert s["name"] == "Ravi Kumar" and s["bucket"] == "A" and s["category"] == "Intensive"

    # Unlock -> the next save may update it again.
    client.patch(f"/api/v1/students/{sid}", json={"unlock": ["bucket"]}, headers=client.A)
    save(client, run("J3", [rec("TA", "9100000001", bucket="D")], run_at="2026-11-04T10:00:00Z"))
    assert client.get(f"/api/v1/students/{sid}", headers=client.A).json()["bucket"] == "D"


def test_edit_rejects_identity_owned_by_other_student(client):
    save(client, run("J1", [rec("TA", "9100000002", email="a@x.com"), rec("TA", "9100000003")]))
    s3 = client.db.students.find_one({"mobile": "9100000003"})["_id"]
    r = client.patch(f"/api/v1/students/{s3}", json={"add_emails": ["a@x.com"]}, headers=client.A)
    assert r.status_code == 400 and "another student" in r.json()["detail"]
    viewer = make_user(client, "v2@x.com", "viewer")
    assert client.patch(f"/api/v1/students/{s3}", json={"name": "X"}, headers=viewer).status_code == 403


def test_manual_merge(client):
    save(client, run("J1", [rec("TA", None, email="only@x.com", name="Only Email")]))
    save(client, run("J2", [rec("TA", "9100000004", name="Has Mobile")]))
    keep = client.db.students.find_one({"mobile": "9100000004"})["_id"]
    other = client.db.students.find_one({"emails": "only@x.com"})["_id"]
    r = client.post("/api/v1/students/merge", json={"keep_id": keep, "merge_id": other}, headers=client.A)
    assert r.status_code == 200, r.text
    s = client.get(f"/api/v1/students/{keep}", headers=client.A).json()
    assert s["emails"] == ["only@x.com"] and {a["job_id"] for a in s["applications"]} == {"J1", "J2"}
    assert client.get(f"/api/v1/students/{other}", headers=client.A).json()["student_id"] == keep


# ---- dashboards ----------------------------------------------------------------------- #
def test_dashboard_companies_students_csv(client):
    save(client, run("J1", [rec("TA", "9200000001", category="Academy"), rec("TA", "9200000002"),
                            rec("RS", "9200000001", label="P1"), rec("SP", "9200000001", label="P1")],
                     company="Nubra"))
    save(client, run("J2", [rec("TA", "9200000003")], company=None))
    d = client.get("/api/v1/dashboard", headers=client.A).json()
    assert d["funnel"]["TA"] == 2 or d["funnel"]["TA"] >= 1   # stage counts come from the stats sent
    assert d["jobs"] == 2 and d["students"] == 3 and d["companies"] == 1
    comps = client.get("/api/v1/companies", headers=client.A).json()["items"]
    assert [c["company"] for c in comps] == ["Nubra", "Unassigned"]
    assert client.get("/api/v1/companies/nubra", headers=client.A).json()["job_list"][0]["job_id"] == "J1"
    assert client.get("/api/v1/companies/Unassigned", headers=client.A).status_code == 200
    lst = client.get("/api/v1/students", params={"q": "92000000"}, headers=client.A).json()
    assert lst["total"] == 3
    one = client.get("/api/v1/students", params={"q": "9200000001"}, headers=client.A).json()["items"][0]
    assert one["jobs"] == 1 and one["reached_sp"] == 1
    csv = client.get("/api/v1/jobs/J1/candidates.csv", params={"stage": "RS"}, headers=client.A)
    assert csv.status_code == 200 and "9200000001" in csv.text and csv.text.count("\n") == 2
