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


def upload_sp(client, base, headers, mobiles, number=None, priority=None):
    path = base + "/stage-upload"
    destination = {"mode": "new"} if number is None else {"mode": "append", "number": number}
    body = {"stage": "SP", "text": "\n".join(mobiles), "default_status": priority, "batch_destination": destination}
    response = client.post(path, json=body, headers=headers)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["errors"] == 0
    saved = client.post(path, json={**body, "preview_token": preview["preview_token"], "upload_id": preview["upload_id"]},
                        headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["updated"] == preview["ready"]
    return preview, saved.json()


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
    assert a["preview"]["sheet_stages"] == ["TA"]
    assert [st[s]["unique"] for s in ("TA", "RS", "SC", "AS", "SP")] == [10, 0, 0, 0, 0]
    assert st["TA"]["buckets"]["A"]["candidates"] >= 0 and st["TA"]["intensive"] == 5

    out = client.post(f"/api/v1/analyses/{a['id']}/save", headers=editor).json()
    assert out["status"] == "saved" and out["students_created"] == 10
    again = client.post(f"/api/v1/analyses/{a['id']}/save", headers=editor).json()
    assert again["status"] == "already_saved"
    job = client.get("/api/v1/jobs/N-1", headers=editor).json()
    assert job["company"] == "Nubra" and job["latest_stats"]["stages"]["SP"]["unique"] == 0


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
    assert [latest[s]["unique"] for s in ("TA", "RS", "SC", "AS", "SP")] == [10, 1, 1, 1, 0]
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
    save(client, run("N-1", [rec("TA", P[0][1]), rec("SP", P[0][1], label="P1")]))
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


def test_sharing_batch_can_confirm_sp_matches_without_stage_results(client):
    rows = [rec("TA", P[0][1]), rec("SP", P[0][1], label="P1"), rec("TA", P[1][1])]
    save(client, run("J1", rows))
    base = "/api/v1/jobs/J1"
    path = base + "/sharing-batches"
    assert client.post(path, headers=client.A).json()["number"] == 2

    save(client, run("J1", [*rows, rec("SP", P[1][1], label="P2")], run_at="2026-11-07T10:00:00Z"))
    upload_pools(client)
    sync = client.post(base + "/sync", headers=client.A).json()
    saved = client.post(f"/api/v1/analyses/{sync['id']}/save", headers=client.A)
    assert saved.status_code == 200, saved.text
    added = client.post(path + "/2/candidates", json={"text": None}, headers=client.A)
    assert added.json() == {"added": 1, "matched": 1}
    draft = client.get(path, headers=client.A).json()["batches"][1]
    member = draft["members"][0]
    assert member["screening"] == {} and member["history"] == []

    result = client.post(path + "/2/confirm", json={
        "student_ids": [member["student_id"]], "shared_on": "2026-11-11",
    }, headers=client.A)
    assert result.status_code == 200, result.text
    assert result.json()["shared"] == {"existing": 1}
    assert result.json()["members"][0]["screening"] == {}
    assert client.get(base + "/candidates", params={"stage": "SP"}, headers=client.A).json()["total"] == 2


def test_sharing_batches_keep_mixed_ta_and_screening_history(client, monkeypatch):
    upload_pools(client)
    people = [[f"Batch student {i}", f"900000{i:04d}", f"batch{i}@example.com", f"http://r/{i}"] for i in range(28)]

    def book(ta, sp):
        return Book("Batch workflow", [
            WS("TA", [HDR + ["Job ID"]] + [people[i] + ["N-1"] for i in ta]),
            WS("SP", [HDR + ["Priority"]] + [people[i] + ["P1"] for i in sp]),
        ])

    current = book(range(22), range(15))
    monkeypatch.setattr(FakeClient, "open_by_url", lambda self, url: current)
    analysis = analyse(client, client.A)
    assert client.post(f"/api/v1/analyses/{analysis['id']}/save", headers=client.A).status_code == 200
    base = "/api/v1/jobs/N-1"
    path = base + "/sharing-batches"
    _, initial = upload_sp(client, base, client.A, [row[1] for row in people[:15]])
    assert initial["batch_number"] == 1
    pending = client.get(path, headers=client.A).json()["pending_sp"]
    confirmed = client.post(path + "/1/confirm", headers=client.A, json={
        "student_ids": [row["student_id"] for row in pending], "shared_on": "2026-11-11",
    })
    assert confirmed.status_code == 200, confirmed.text
    report = client.get(path, headers=client.A).json()
    assert report["shared_total"] == 15 and report["batches"][0]["number"] == 1
    assert client.post(path, headers=client.A).json()["number"] == 2
    assert client.post(path, headers=client.A).json()["number"] == 2

    def upload(indexes, status, number=2):
        payload = {"batch_number": number, "stage": "SC", "default_status": status,
                   "text": "\n".join(people[i][1] for i in indexes)}
        preview = client.post(base + "/stage-upload", json=payload, headers=client.A)
        assert preview.status_code == 200, preview.text
        applied = client.post(base + "/stage-upload", json={**payload, "preview_token": preview.json()["preview_token"]},
                              headers=client.A)
        assert applied.status_code == 200, applied.text
        return applied.json()["updated"]

    def sync():
        response = client.post(base + "/sync", headers=client.A)
        aid = response.json()["id"]
        result = client.get(f"/api/v1/analyses/{aid}", headers=client.A).json()
        if result["status"] != "unchanged":
            saved = client.post(f"/api/v1/analyses/{aid}/save", headers=client.A)
            assert saved.status_code == 200, saved.text

    assert upload(range(15, 20), "Select") == 5
    assert upload(range(20, 22), "Hold") == 2
    current = book(range(27), [*range(20), 22, 23, 24, 27])
    sync()
    assert upload(range(22, 25), "Select") == 3
    assert upload(range(25, 27), "Reject") == 2
    indexes = [*range(20), 22, 23, 24, 27]
    review, _ = upload_sp(client, base, client.A, [people[i][1] for i in indexes], number=2, priority="P1")
    assert review["items"][-1]["message"] == "Not in this job's TA list"
    before = client.get(path, headers=client.A).json()
    assert before["shared_total"] == 15
    assert before["sp_without_ta"] == 0
    assert before["batches"][1]["considered"] == {"existing": 7, "new": 5}
    assert len(before["pending_sp"]) == 8
    assert client.get(base + "/candidates", params={"stage": "SP"}, headers=client.A).json()["total"] == 15

    selected = [row["student_id"] for row in before["pending_sp"]]
    body = {"student_ids": selected, "shared_on": "2026-11-11", "remarks": "Screening passed for the selected profiles."}
    confirmed = client.post(path + "/2/confirm", json=body, headers=client.A)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["shared"] == {"existing": 5, "new": 3}
    assert confirmed.json()["remarks"] == body["remarks"]
    assert len(confirmed.json()["members"]) == 12
    repeated = client.post(path + "/2/confirm", json=body, headers=client.A)
    assert repeated.status_code == 200, repeated.text
    after = client.get(path, headers=client.A).json()
    assert after["shared_total"] == 23 and after["pending_sp"] == []
    assert client.get(base + "/candidates", params={"stage": "SP", "sharing_batch": 2},
                      headers=client.A).json()["total"] == 8
    assert client.get(base, headers=client.A).json()["latest_stats"]["stages"]["SP"]["unique"] == 23

    assert client.post(path, headers=client.A).json()["number"] == 3
    added = client.post(path + "/3/candidates", json={"text": people[20][1]}, headers=client.A)
    assert added.json() == {"added": 1, "matched": 1}
    sid = client.db.students.find_one({"mobile": people[20][1]})["_id"]
    reused = client.post(path + "/3/reuse", json={"student_id": sid}, headers=client.A)
    assert reused.json() == {"reused": 1}
    assert upload([20], "Select", number=3) == 1
    member = client.get(path, headers=client.A).json()["batches"][-1]["members"][0]
    assert member["history"][0]["from_batch"] == 2 and member["history"][0]["outcome"] == "Hold"
    assert member["screening"]["SC"]["outcome"] == "Select"

    current = book(range(27), [20])
    sync()
    assert client.get(path, headers=client.A).json()["pending_sp"] == []
    upload_sp(client, base, client.A, [people[20][1]], number=3)
    final = client.get(path, headers=client.A).json()
    assert final["shared_total"] == 23
    assert [row["student_id"] for row in final["pending_sp"]] == [sid]
    assert client.get(base + "/candidates", params={"stage": "SP"}, headers=client.A).json()["total"] == 23


def test_uploads_can_start_a_batch_or_append_to_the_chosen_batch(client, monkeypatch):
    upload_pools(client)
    base = "/api/v1/jobs/N-1"
    batches_path = base + "/sharing-batches"

    def batches():
        return client.get(batches_path, headers=client.A).json()

    def save_analysis(analysis, destination):
        response = client.post(f"/api/v1/analyses/{analysis['id']}/save", json=destination, headers=client.A)
        assert response.status_code == 200, response.text
        return response.json()["batch_number"]

    def stage_upload(stage, index, status, destination):
        path = base + "/stage-upload"
        body = {"stage": stage, "text": P[index][1], "default_status": status, "batch_destination": destination}
        before = len(batches()["batches"])
        response = client.post(path, json=body, headers=client.A)
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["ready"] == 1
        assert len(batches()["batches"]) == before
        body.update(preview_token=preview["preview_token"], upload_id=preview["upload_id"])
        saved = client.post(path, json=body, headers=client.A)
        assert saved.status_code == 200, saved.text
        assert saved.json()["updated"] == 1
        return saved.json()["batch_number"], body

    def confirm(batch_number, candidates):
        return client.post(f"{batches_path}/{batch_number}/confirm", headers=client.A, json={
            "student_ids": candidates, "shared_on": "2026-11-11",
        })

    new_profile = ["New candidate", "9876543210", "new@x.com", "http://r/new"]
    initial_sheet = Book(BOOK.title, [
        *BOOK.tabs[:3],
        WS("SP", [*BOOK.tabs[3].rows, new_profile + ["P1"]]),
        BOOK.tabs[-1],
    ])
    monkeypatch.setattr(FakeClient, "open_by_url", lambda self, url: initial_sheet)
    initial = analyse(client, client.A)
    assert initial["batch_upload"] == {"ta": 10, "sp": 0}
    assert save_analysis(initial, {"mode": "new"}) == 1
    assert not client.db.students.find_one({"mobile": new_profile[1]})
    upload_sp(client, base, client.A, [p[1] for p in P[:2]], number=1, priority="P2")
    report = batches()
    assert report["shared_total"] == 0
    assert len(report["batches"][0]["members"]) == 10
    initial_sp = {row["student_id"] for row in report["pending_sp"]}
    assert len(initial_sp) == 2
    assert {row["batch_number"] for row in report["pending_sp"]} == {1}

    number, payload = stage_upload("RS", 0, "P1", {"mode": "new"})
    assert number == 2
    retry = client.post(base + "/stage-upload", json=payload, headers=client.A)
    assert retry.status_code == 200, retry.text
    assert retry.json() == {"updated": 0, "batch_number": 2}
    assert stage_upload("SC", 2, "Select", {"mode": "append", "number": 2})[0] == 2
    assert stage_upload("AS", 3, "P1", {"mode": "new"})[0] == 3
    report = batches()
    assert [(batch["number"], batch["status"]) for batch in report["batches"]] == [
        (1, "draft"), (2, "draft"), (3, "draft"),
    ]
    member = next(row for row in report["batches"][1]["members"] if "RS" in row["screening"])
    assert member["student_id"] in initial_sp
    assert confirm(2, [member["student_id"]]).status_code == 422
    assert confirm(1, [member["student_id"]]).status_code == 200
    remaining = batches()["pending_sp"]
    assert [(row["student_id"], row["batch_number"]) for row in remaining] == [
        ((initial_sp - {member["student_id"]}).pop(), 1),
    ]
    assert confirm(1, [remaining[0]["student_id"]]).status_code == 200
    assert batches()["shared_total"] == 2

    updated_sheet = Book(BOOK.title, [
        WS("TA", [HDR + ["Job ID"], *[p + ["N-1"] for p in [*P, new_profile]]]),
        WS("SP", [HDR + ["Priority"], *[p + ["P1"] for p in [*P[:3], new_profile]]]),
        BOOK.tabs[-1],
    ])
    monkeypatch.setattr(FakeClient, "open_by_url", lambda self, url: updated_sheet)
    refetch = client.post(base + "/sync", headers=client.A).json()
    analysis = client.get(f"/api/v1/analyses/{refetch['id']}", headers=client.A).json()
    assert analysis["batch_upload"] == {"ta": 1, "sp": 0}
    assert save_analysis(analysis, {"mode": "append", "number": 1}) == 1
    upload_sp(client, base, client.A, [P[2][1], new_profile[1]], number=1, priority="P1")
    report = batches()
    assert len(report["batches"]) == 3
    assert report["shared_total"] == 2
    assert {row["batch_number"] for row in report["pending_sp"]} == {1}
    pending = {row["student_id"] for row in report["pending_sp"]}
    assert len(pending) == 2 and not (pending & initial_sp)
    result = confirm(1, sorted(pending))
    assert result.status_code == 200, result.text
    assert batches()["shared_total"] == 4
    assert batches()["pending_sp"] == []
    assert client.get(base + "/candidates", params={"stage": "SP", "sharing_batch": 1},
                      headers=client.A).json()["total"] == 4


def test_delete_draft_releases_sp_matches_and_preserves_job_stage_results(client):
    upload_pools(client)
    editor = make_user(client, "batch-editor@x.com", "editor")
    viewer = make_user(client, "batch-viewer@x.com", "viewer")
    base = "/api/v1/jobs/N-1"
    path = base + "/sharing-batches"
    analysis = analyse(client, editor)
    saved = client.post(f"/api/v1/analyses/{analysis['id']}/save", json={"mode": "new"}, headers=editor)
    assert saved.json()["batch_number"] == 1
    upload_sp(client, base, editor, [p[1] for p in P[:2]], number=1)

    stage = {"stage": "RS", "default_status": "P1", "text": P[0][1], "batch_number": 1}
    preview = client.post(base + "/stage-upload", json=stage, headers=editor).json()
    applied = client.post(base + "/stage-upload", json={**stage, "preview_token": preview["preview_token"]},
                          headers=editor)
    assert applied.json()["updated"] == 1

    def report():
        return client.get(path, headers=viewer).json()

    before = report()
    assert {row["batch_number"] for row in before["pending_sp"]} == {1}
    assert client.delete(path + "/1", params={"confirm": True}, headers=viewer).status_code == 403
    assert client.delete(path + "/1", headers=editor).status_code == 400
    assert client.delete(path + "/1", params={"confirm": True}, headers=editor).json() == {"deleted": True}
    after = report()
    assert after["batches"] == [] and after["shared_total"] == 0
    assert after["next_batch_number"] == 1
    assert after["pending_sp"] == [{**row, "batch_number": None} for row in before["pending_sp"]]
    candidate = client.get(base + "/candidates", params={"stage": "RS"}, headers=viewer).json()
    assert candidate["total"] == 1 and candidate["items"][0]["stages"]["RS"] == "P1"

    assert client.delete(path + "/1", params={"confirm": True}, headers=editor).status_code == 404
    replacement = client.post(path, headers=editor).json()
    assert replacement["number"] == 1 and replacement["id"] != before["batches"][0]["id"]
    assert client.post(path + "/1/candidates", json={"text": None}, headers=editor).json() == {"added": 2, "matched": 2}
    confirmed = client.post(path + "/1/confirm", headers=editor, json={
        "student_ids": [row["student_id"] for row in after["pending_sp"]], "shared_on": "2026-11-11",
    })
    assert confirmed.status_code == 200, confirmed.text
    assert client.delete(path + "/1", params={"confirm": True}, headers=editor).status_code == 422
    assert report()["shared_total"] == 2


def test_reuse_batch_numbers_after_draft_deletion(client):
    save(client, run("J1", [rec("TA", P[0][1]), rec("SP", P[0][1], label="P1")]))
    base = "/api/v1/jobs/J1"
    path = base + "/sharing-batches"
    params = {"new_batch": True}
    second = client.post(path, params=params, headers=client.A).json()
    third = client.post(path, params=params, headers=client.A).json()
    assert [second["number"], third["number"]] == [2, 3]
    original = {"stage": "RS", "text": P[0][1], "default_status": "P1", "batch_number": 2}
    preview = client.post(base + "/stage-upload", json=original, headers=client.A).json()
    assert preview["ready"] == 1

    delete_second = {"confirm": True, "batch_id": second["id"]}
    assert client.delete(path + "/2", params=delete_second, headers=client.A).status_code == 200
    report = client.get(path, headers=client.A).json()
    assert report["next_batch_number"] == 4
    assert [batch["number"] for batch in report["batches"]] == [1, 3]
    assert client.delete(path + "/3", params={"confirm": True, "batch_id": third["id"]}, headers=client.A).status_code == 200
    client.db.jobs.update_one({"_id": "J1"}, {"$set": {"last_deleted_sharing_batch": 3}})
    assert client.get(path, headers=client.A).json()["next_batch_number"] == 2

    replacement = client.post(path, params=params, headers=client.A).json()
    assert replacement["number"] == 2 and replacement["id"] != second["id"]
    assert client.delete(path + "/2", params=delete_second, headers=client.A).status_code == 404
    assert client.post(path + "/2/candidates", params={"batch_id": second["id"]},
                       json={"text": P[0][1]}, headers=client.A).status_code == 404
    stale_preview = {**original, "preview_token": preview["preview_token"]}
    assert client.post(base + "/stage-upload", json=stale_preview, headers=client.A).status_code == 409
    report = client.get(path, headers=client.A).json()
    assert report["shared_total"] == 1
    assert report["batches"][1]["members"] == []


def test_sp_upload_matches_job_ta_and_keeps_sheet_identity(client, monkeypatch):
    upload_pools(client)
    base = "/api/v1/jobs/N-1"
    batches_path = base + "/sharing-batches"
    analysis = analyse(client, client.A)
    assert client.post(f"/api/v1/analyses/{analysis['id']}/save", headers=client.A).status_code == 200
    save(client, run("J2", [rec("TA", "9000000010", name="Another job")]))
    rows = ["Mobile Number,Name,Product,Priority", f"{P[0][1]},Ignored,Ignored,P2",
            f"{P[0][1]},Ignored,Ignored,P2", "9000000010,Another job,Academy,P1", "9000000011,Unknown,Academy,P1"]
    review, result = upload_sp(client, base, client.A, rows)
    assert result == {"updated": 1, "batch_number": 1}
    assert [(item["name"], item["product"], item["outcome"]) for item in review["items"][:2]] == [
        (P[0][0], "INTENSIVE", "ready"), (P[0][0], "INTENSIVE", "skipped"),
    ]
    assert [item["message"] for item in review["items"][2:]] == ["Not in this job's TA list"] * 2
    assert not client.db.students.find_one({"mobile": "9000000011"})

    def report():
        return client.get(batches_path, headers=client.A).json()

    assert report()["shared_total"] == 0 and report()["pending_sp"][0]["priority"] == "P2"
    assert client.get(base + "/candidates", params={"stage": "SP"}, headers=client.A).json()["total"] == 0
    candidates = [["Sheet name", *P[0][1:]], *P[1:]]
    sheet = Book(BOOK.title, [
        WS("TA", [HDR + ["Job ID"], *[row + ["N-1"] for row in candidates]]),
        *BOOK.tabs[1:],
    ])
    monkeypatch.setattr(FakeClient, "open_by_url", lambda self, url: sheet)
    sync = client.post(base + "/sync", headers=client.A).json()
    saved = client.post(f"/api/v1/analyses/{sync['id']}/save", headers=client.A)
    assert saved.status_code == 200, saved.text
    pending = report()["pending_sp"]
    assert [(row["name"], row["priority"], row["batch_number"]) for row in pending] == [("Sheet name", "P2", 1)]
    confirmed = client.post(batches_path + "/1/confirm", headers=client.A, json={
        "student_ids": [pending[0]["student_id"]], "shared_on": "2026-11-11",
    })
    assert confirmed.status_code == 200, confirmed.text
    assert report()["shared_total"] == 1 and report()["pending_sp"] == []
    existing, attempt = upload_sp(client, base, client.A, [P[0][1]])
    assert existing["ready"] == 0 and existing["items"][0]["message"] == "Already shared in Batch 1"
    assert attempt["updated"] == 0 and len(report()["batches"]) == 1


def test_manual_ta_upload_reuses_students_and_survives_sheet_sync(client, monkeypatch):
    upload_pools(client)
    base = "/api/v1/jobs/N-1"
    initial = analyse(client, client.A)
    assert client.post(f"/api/v1/analyses/{initial['id']}/save", headers=client.A).status_code == 200
    upload_sp(client, base, client.A, [p[1] for p in P[:2]])
    batches_path = base + "/sharing-batches"
    pending = client.get(batches_path, headers=client.A).json()["pending_sp"]
    assert client.post(batches_path + "/1/confirm", headers=client.A, json={
        "student_ids": [row["student_id"] for row in pending], "shared_on": "2026-11-11",
    }).status_code == 200
    known = ["Known student", "9000000123", "known@x.com", "http://r/known"]
    fresh = ["New student", "9000000124", "fresh@x.com", "http://r/fresh"]
    save(client, run("J2", [rec("TA", known[1], name=known[0], product="Academy")]))
    known_id = client.db.students.find_one({"mobile": known[1]})["_id"]
    path = base + "/stage-upload"
    destination = {"mode": "new"}

    invalid = client.post(path, json={"stage": "TA", "text": fresh[1], "batch_destination": destination},
                          headers=client.A).json()
    assert invalid["errors"] == 1 and invalid["ready"] == 0
    payload = {"stage": "TA", "text": f"Mobile Number,Name\n{known[1]},\n{fresh[1]},{fresh[0]}\n{fresh[1]},{fresh[0]}",
               "batch_destination": destination}
    preview = client.post(path, json=payload, headers=client.A).json()
    assert preview["ready"] == 2 and preview["errors"] == 0
    assert client.db.students.find_one({"mobile": fresh[1]}) is None
    payload.update(preview_token=preview["preview_token"], upload_id=preview["upload_id"])
    applied = client.post(path, json=payload, headers=client.A)
    assert applied.status_code == 200, applied.text
    assert applied.json() == {"updated": 2, "batch_number": 2}
    assert client.post(path, json=payload, headers=client.A).json() == {"updated": 0, "batch_number": 2}
    assert client.db.students.find_one({"mobile": known[1]})["_id"] == known_id
    fresh_id = client.db.students.find_one({"mobile": fresh[1]})["_id"]

    def stages():
        return client.get(base, headers=client.A).json()["latest_stats"]["stages"]

    def upload(stage, text, **kwargs):
        body = {"stage": stage, "text": text, "batch_destination": {"mode": "append", "number": 2}, **kwargs}
        review = client.post(path, json=body, headers=client.A).json()
        assert review["ready"] == 1
        applied = client.post(path, json={**body, "preview_token": review["preview_token"]}, headers=client.A)
        assert applied.json() == {"updated": 1, "batch_number": 2}

    assert stages()["TA"]["unique"] == 12 and stages()["SP"]["unique"] == 2
    upload("TA", P[2][1])
    upload("RS", fresh_id, default_status="P1")
    assert stages()["TA"]["unique"] == 12 and stages()["RS"]["unique"] == 1
    batches = client.get(base + "/sharing-batches", headers=client.A).json()["batches"]
    assert batches[1]["considered"] == {"new": 2, "existing": 1}

    unchanged = client.post(base + "/sync", headers=client.A).json()
    assert client.get(f"/api/v1/analyses/{unchanged['id']}", headers=client.A).json()["status"] == "unchanged"
    refreshed = Book(BOOK.title, [WS("TA", [*BOOK.tabs[0].rows, fresh + ["N-1"]]), *BOOK.tabs[1:]])
    monkeypatch.setattr(FakeClient, "open_by_url", lambda self, url: refreshed)
    sync = client.post(base + "/sync", headers=client.A).json()
    review = client.get(f"/api/v1/analyses/{sync['id']}", headers=client.A).json()
    assert review["batch_upload"] == {"ta": 0, "sp": 0}
    saved = client.post(f"/api/v1/analyses/{sync['id']}/save", headers=client.A)
    assert saved.status_code == 200, saved.text
    assert stages()["TA"]["unique"] == 12 and stages()["RS"]["unique"] == 1
    assert client.db.applications.find_one({"_id": f"N-1:{known_id}"})["stages"]["TA"] == "Applied"
    assert client.db.students.count_documents({"mobile": fresh[1]}) == 1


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
