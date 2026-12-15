"""Resume shortlisting with synthetic files and an in-memory database; no network."""
from datetime import timedelta
import json
import io
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import shortlisting, shortlisting_download
from app.auth import make_token
from app.normalize import now_utc
from app.vendor.resume_tool.app import ResumeError
from test_api import H, client, rec, run as job_run, save

BASE = "/api/v1/resume-shortlists"
TEXT = "phone,resume_link,name\n9000000001,https://example.com/python.txt,Asha\n9000000002,https://example.com/java.txt,Ravi"


@pytest.fixture(autouse=True)
def no_external_ocr(monkeypatch):
    # These tests exercise parsing/ranking without loading external OCR models.
    monkeypatch.setattr(shortlisting.extractor.pdf_ocr, "available", lambda: False)


@pytest.fixture()
def resumes(monkeypatch):
    def download(url):
        if "bad" in url:
            raise ResumeError("download", "HTTP 404")
        skills = "Python, SQL" if "python" in url else "Java, Spring Boot"
        return (f"Candidate\nSkills\n{skills}\nProjects\nInventory Platform\n"
                f"Built a production inventory service using {skills}.\nEducation\nBachelor of Technology\n").encode()
    monkeypatch.setattr(shortlisting_download, "download", download)


def start(client, text=TEXT, **kwargs):
    response = client.post(BASE, json={"text": text, "must_have": "Python, SQL", **kwargs}, headers=H)
    assert response.status_code == 202, response.text
    sid = response.json()["id"]
    return client.get(f"{BASE}/{sid}", headers=H).json()


def test_csv_and_tsv_normalize_phones_and_keep_names():
    result = shortlisting.parse_candidates("\ufeff\nName\tMobile\tResume Link\nAsha\t+91 90000 00001\thttps://example.com/r.pdf\n")
    assert result["candidates"] == [{"name": "Asha", "phone": "9000000001", "resume_link": "https://example.com/r.pdf"}]


def test_pasted_lines_and_exact_duplicates():
    result = shortlisting.parse_candidates("9000000001, https://example.com/r.txt\n+91 9000000001 https://example.com/r.txt")
    assert len(result["candidates"]) == 1
    assert result["duplicates"] == 1


@pytest.mark.parametrize("text", [
    "9000000001 https://example.com/a\n9000000001 https://example.com/b",
    "123 https://example.com/r.pdf", "9000000001 file:///etc/passwd",
    "phone,name\n9000000001,Asha", "", "\n".join(f"9000000001 https://example.com/r{i}.pdf" for i in range(501)),
])
def test_invalid_candidate_input_is_rejected(text):
    with pytest.raises(ValueError):
        shortlisting.parse_candidates(text)


def test_unknown_skills_are_rejected_and_or_groups_preserved():
    assert shortlisting.requirements("Python, Django or FastAPI", "Docker")["must"] == [["Python"], ["Django", "FastAPI"]]
    with pytest.raises(ValueError, match="Zorbo"):
        shortlisting.requirements("Python, Zorbo", "")


def test_large_evidence_keeps_valid_json_and_original_offsets():
    value = json.dumps([{"start": 17, "end": 23, "evidence": "Python " * 100} for _ in range(100)])
    encoded = shortlisting.bounded_evidence(value, 2000)
    entries = json.loads(encoded)
    assert len(encoded) <= 2000
    assert entries[0]["start"] == 17 and entries[0]["end"] == 23
    assert entries[-1]["truncated_entries"] > 0
    projects = shortlisting.bounded_evidence(json.dumps({"projects": [{"description": "x" * 3000}]}), 1000)
    assert json.loads(projects)["truncated"] is True


def test_docx_file_parsing_preserves_tables_and_skills(client, monkeypatch):
    from docx import Document
    document = Document()
    document.add_paragraph("Asha")
    document.add_paragraph("Skills")
    document.add_table(rows=1, cols=1).cell(0, 0).text = "Python, SQL"
    document.add_paragraph("Education")
    document.add_paragraph("Bachelor of Technology")
    output = io.BytesIO()
    document.save(output)
    monkeypatch.setattr(shortlisting_download, "download", lambda url: output.getvalue())
    doc = start(client, "9000000001 https://example.com/resume.docx")
    rows = client.get(f"{BASE}/{doc['id']}/results", headers=H).json()["items"]
    assert doc["status"] == "done" and doc["succeeded"] == 1
    assert rows[0]["must_have_matched"] == "2 of 2"


def test_pdf_text_extraction_and_page_limit(client, monkeypatch):
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    for index in range(21):
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        text = b"Candidate) Tj 0 -20 Td (Skills) Tj 0 -20 Td (Python, SQL" if index == 0 else b"Docker" if index == 20 else b"Education"
        stream.set_data(b"BT /F1 12 Tf 50 750 Td (" + text + b") Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
    data = io.BytesIO()
    writer.write(data)
    monkeypatch.setattr(shortlisting_download, "download", lambda url: data.getvalue())
    doc = start(client, "9000000001 https://example.com/resume.pdf")
    row = client.get(f"{BASE}/{doc['id']}/results", headers=H).json()["items"][0]
    assert doc["succeeded"] == 1 and row["must_have_matched"] == "2 of 2"
    assert "Docker" not in row["technologies"]  # only the first 20 pages are read


def test_extract_skills_from_description(client):
    response = client.post(BASE + "/skills", headers=H, json={"job_description": "Requirements:\nPython and SQL\nGood to have:\nDocker"})
    assert response.status_code == 200
    assert response.json() == {"must_have": "Python, SQL", "good_to_have": "Docker"}


def test_end_to_end_ranking_history_and_exports(client, resumes):
    doc = start(client, top_n=1, title="Backend")
    assert (doc["status"], doc["completed"], doc["succeeded"]) == ("done", 2, 2)
    rows = client.get(f"{BASE}/{doc['id']}/results", headers=H).json()["items"]
    assert rows[0]["phone"] == "9000000001"
    assert rows[0]["rank"] == 1 and rows[0]["must_have_matched"] == "2 of 2"
    assert rows[1]["must_have_matched"] == "0 of 2"
    assert rows[0]["name"] == "Asha" and "Python" in rows[0]["technologies"]
    assert rows[0]["technology_matches"] and rows[0]["sections_metadata"]
    assert client.get(BASE, headers=H).json()[0]["id"] == doc["id"]
    exported = client.get(f"{BASE}/{doc['id']}/export.csv?top_only=true", headers=H)
    assert exported.status_code == 200
    assert "9000000001" in exported.text and "9000000002" not in exported.text
    assert "inputs" not in client.db.resume_shortlists.find_one({"_id": doc["id"]})
    assert client.db.applications.count_documents({}) == 0


def test_failed_resume_does_not_abort_other_candidates(client, resumes):
    doc = start(client, TEXT.replace("java.txt", "bad.txt"))
    assert (doc["status"], doc["succeeded"], doc["failed"]) == ("done", 1, 1)
    rows = client.get(f"{BASE}/{doc['id']}/results", headers=H).json()["items"]
    assert rows[0]["rank"] == 1
    assert rows[1]["status"] == "error" and rows[1]["error_stage"] == "download"
    assert "rank" not in rows[1]
    assert "HTTP 404" in rows[1]["error"]


def test_all_downloads_failing_still_returns_reviewable_run(client, resumes):
    doc = start(client, "9000000001 https://example.com/bad.txt")
    assert doc["status"] == "done" and doc["failed"] == 1
    assert "No readable" in doc["message"]


def test_optional_github_uses_backend_token_and_is_not_returned(client, resumes, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-test-token")
    def github(items, **kwargs):
        assert kwargs["token"].usable_tokens() == ("synthetic-test-token",) and kwargs["scan_method"] == "api"
        for item in items:
            item.row.update(github_tech_stack="Python; SQL", github_status="done", github_notes="Checked")
        return items
    monkeypatch.setattr(shortlisting.extractor, "run_github", github)
    doc = start(client, github=True)
    assert doc["status"] == "done" and doc["github"] is True
    rows = client.get(f"{BASE}/{doc['id']}/results", headers=H).json()["items"]
    assert rows[0]["in_github"] == "Python, SQL"
    assert all(row["github_status"] == "done" for row in rows)
    assert "synthetic-test-token" not in json.dumps(doc)


def test_github_needs_explicit_server_configuration(client, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    response = client.post(BASE, headers=H, json={"text": TEXT, "must_have": "Python", "github": True})
    assert response.status_code == 422 and "GITHUB_TOKEN" in response.json()["detail"]


def test_input_errors_create_no_run(client):
    for fields, status in [({"must_have": "Zorbo"}, 422), ({"job_id": "Missing"}, 404)]:
        response = client.post(BASE, headers=H, json={"text": TEXT, "must_have": "Python", **fields})
        assert response.status_code == status
    assert client.db.resume_shortlists.count_documents({}) == 0


def test_viewers_can_read_but_cannot_start_or_apply(client, resumes):
    doc = start(client)
    viewer = {"_id": "viewer@example.com", "role": "viewer", "active": True, "token_version": 0}
    client.db.users.insert_one(viewer)
    headers = {"Authorization": "Bearer " + make_token(viewer)}
    assert client.get(f"{BASE}/{doc['id']}", headers=headers).status_code == 200
    assert client.get(f"{BASE}/{doc['id']}/export.csv", headers=headers).status_code == 200
    assert client.post(BASE, headers=headers, json={"text": TEXT}).status_code == 403
    assert client.post(BASE + "/preview", headers=headers, json={"text": TEXT}).status_code == 403
    assert client.post(f"{BASE}/{doc['id']}/apply", headers=headers,
                       json={"phones": ["9000000001"], "priority": "P1"}).status_code == 403
    assert client.get(BASE).status_code == 401


def test_apply_previews_then_updates_only_selected_ta_candidates(client, resumes):
    save(client, job_run("J1", [rec("TA", "9000000001"), rec("TA", "9000000002")]))
    doc = start(client, job_id="J1")
    path = f"{BASE}/{doc['id']}/apply"
    body = {"phones": ["9000000001"], "priority": "P2"}
    preview = client.post(path, headers=H, json=body).json()
    assert preview["ready"] == 1 and not preview["errors"]
    assert all(not a["stages"]["RS"] for a in client.db.applications.find())
    response = client.post(path, headers=H, json={**body, "preview_token": preview["preview_token"]})
    assert response.status_code == 200, response.text
    assert response.json()["updated"] == 1
    assert client.db.applications.count_documents({"stages.RS": "P2"}) == 1
    # The existing stage update refreshes the funnel totals too.
    assert client.get("/api/v1/jobs/J1", headers=H).json()["latest_stats"]["stages"]["RS"]["unique"] == 1


def test_apply_detects_conflicts_and_does_not_overwrite_newer_changes(client, resumes):
    save(client, job_run("J1", [rec("TA", "9000000001")]))
    doc = start(client, job_id="J1")
    path = f"{BASE}/{doc['id']}/apply"
    body = {"phones": ["9000000001"], "priority": "P1"}
    preview = client.post(path, headers=H, json=body).json()
    app = client.db.applications.find_one()
    client.db.applications.update_one({"_id": app["_id"]}, {"$set": {"stages.RS": "P3", "manual_stages.RS": "P3"}})
    response = client.post(path, headers=H, json={**body, "preview_token": preview["preview_token"]})
    assert response.status_code == 409
    assert client.db.applications.find_one()["stages"]["RS"] == "P3"


def test_apply_skips_non_applicants_and_rejects_unranked_or_foreign_phones(client, resumes):
    save(client, job_run("J1", [rec("TA", "9000000002")]))
    doc = start(client, job_id="J1")
    path = f"{BASE}/{doc['id']}/apply"
    preview = client.post(path, headers=H, json={"phones": ["9000000001"], "priority": "P1"}).json()
    assert preview["ready"] == 0 and preview["items"][0]["outcome"] == "skipped"
    assert client.post(path, headers=H, json={"phones": ["9000000099"], "priority": "P1"}).status_code == 422


def test_stale_run_is_reported_as_failed(client):
    doc = shortlisting.create(client.db, SimpleNamespace(text=TEXT, must_have="Python", good_to_have="",
        job_description="", job_id=None, github=False, top_n=20, title=""), {"_id": "test"})
    client.db.resume_shortlists.update_one({"_id": doc["id"]}, {"$set": {"updated_at": now_utc() - timedelta(hours=1)}})
    assert client.get(f"{BASE}/{doc['id']}", headers=H).json()["status"] == "failed"
    shortlisting.run(client.db, doc["id"])
    assert client.db.resume_shortlist_results.count_documents({}) == 0


def test_deleting_job_cleans_up_its_shortlist_results(client, resumes):
    from test_api import admin_headers
    save(client, job_run("J1", [rec("TA", "9000000001")]))
    start(client, job_id="J1")
    response = client.delete("/api/v1/jobs/J1?confirm=true", headers=admin_headers(client))
    assert response.status_code == 200
    assert client.db.resume_shortlists.count_documents({}) == 0
    assert client.db.resume_shortlist_results.count_documents({}) == 0


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "192.168.0.1"])
def test_download_rejects_private_networks(monkeypatch, address):
    monkeypatch.setattr(shortlisting_download.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", (address, 443))])
    with pytest.raises(ResumeError, match="publicly accessible"):
        shortlisting_download.public_url("https://example.com/resume.pdf")


def test_download_validates_redirect_targets_before_fetching(monkeypatch):
    seen = []
    def validate(url):
        seen.append(url)
        if "127.0.0.1" in url:
            raise ResumeError("download", "blocked")
    response = Mock(status_code=302, headers={"Location": "http://127.0.0.1/secrets"})
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=None)
    session = Mock()
    session.__enter__ = Mock(return_value=session)
    session.__exit__ = Mock(return_value=None)
    session.get.return_value = response
    monkeypatch.setattr(shortlisting_download, "public_url", validate)
    monkeypatch.setattr(shortlisting_download.requests, "Session", lambda: session)
    with pytest.raises(ResumeError, match="blocked"):
        shortlisting_download._fetch("https://example.com/resume.pdf")
    assert len(seen) == 2 and session.get.call_count == 1
