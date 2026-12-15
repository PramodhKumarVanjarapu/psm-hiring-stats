"""Native parity workflows: synthetic inputs, no real Google/Gemini/GitHub calls."""
import io
import json
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from app import shortlisting, shortlisting_download, shortlisting_integrations as integrations, shortlisting_io
from app.vendor.resume_tool import gemini_fallback, pdf_ocr
from app.shortlisting_models import ShortlistInput
from test_api import H, client
from test_resume_shortlisting import resumes, start

BASE = "/api/v1/resume-shortlists"
RESULTS = "phone,name,status,tech_skills,tech_projects,tech_experience,github_tech_stack,num_external_projects\n9000000001,Asha,ok,Python,Python,Python,,2\n9000000002,Ravi,ok,Java,Java,,,1"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(pdf_ocr, "available", lambda: False)


def saved(client, text=RESULTS, **kwargs):
    return start(client, text, analyse_resumes=False, input_type="results", **kwargs)


def rows(client, doc, **query):
    response = client.post(f"{BASE}/{doc['id']}/query", headers=H, json=query)
    assert response.status_code == 200, response.text
    return response.json()


def test_resume_analysis_can_run_without_a_job_or_ranking(client, resumes):
    doc = start(client, rank=False, must_have="")
    assert doc["status"] == "done" and doc["must"] == []
    found = rows(client, doc)
    assert len(found["items"]) == 2 and "rank" not in found["available_columns"]


def test_rank_saved_results_without_downloading_resumes(client, monkeypatch):
    monkeypatch.setattr(shortlisting_download, "download", lambda url: pytest.fail("Unexpected resume download"))
    doc = saved(client, must_have="Python")
    assert doc["status"] == "done"
    assert rows(client, doc)["items"][0]["phone"] == "9000000001"


def test_custom_weights_change_evidence_order(client):
    text = "phone,tech_projects,tech_experience,status\n9000000001,Python,,ok\n9000000002,,Python,ok"
    first = saved(client, text, must_have="Python", weights={"projects": 100, "experience": 0, "github": 0, "listed": 0})
    second = saved(client, text, must_have="Python", weights={"projects": 0, "experience": 100, "github": 0, "listed": 0})
    assert rows(client, first)["items"][0]["phone"] == "9000000001"
    assert rows(client, second)["items"][0]["phone"] == "9000000002"


def test_github_only_with_optional_phone_and_no_resume_download(client, monkeypatch):
    monkeypatch.setattr(integrations, "github_tokens", lambda: {"synthetic-token": "test"})
    def github(items, **kwargs):
        assert len(items) == 2
        assert kwargs["max_repos"] == 45 and kwargs["initial_repo_budget"] == 7
        for item in items:
            item.row.update(github_tech_stack="Python", github_status="done")
    monkeypatch.setattr(shortlisting.extractor, "run_github", github)
    doc = start(client, "https://github.com/ashadev\n9000000002, https://github.com/ravidev",
        analyse_resumes=False, input_type="github", github=True, rank=False, max_repos=45, initial_repo_budget=7)
    found = rows(client, doc)["items"]
    assert doc["status"] == "done" and len(found) == 2
    assert len({row["row_id"] for row in found}) == 2
    assert all(row["github_status"] == "done" for row in found)


def test_advanced_priorities_use_project_thresholds_and_evidence(client):
    projects = json.dumps({"projects": [{"project_name": "Inventory", "technologies": ["Python"]}]})
    data = io.StringIO()
    import csv
    writer = csv.writer(data)
    writer.writerow(["phone", "status", "tech_projects", "tech_experience", "github_tech_stack", "projects_json", "num_external_projects", "github_status"])
    writer.writerow(["9000000001", "ok", "Python", "Python", "Python", projects, 1, "done"])
    doc = saved(client, data.getvalue(), must_have="Python", advanced_ranking=True, min_matching_projects=1)
    candidate = rows(client, doc)["items"][0]
    assert candidate["priority"] == "P1" and candidate["shortlisting_eligible"] is True
    assert candidate["matching_projects_count"] == 1


def test_placement_alone_and_competency_tiebreaker(client, monkeypatch):
    monkeypatch.setattr(integrations, "placement_available", lambda: True)
    monkeypatch.setattr(integrations, "load_placement", lambda value: {
        "9000000001": {"levels": {"DSA": ("L1", "Cleared")}, "tr": {"TR1": "Cleared"}, "bucket": "A", "score": "88"},
        "9000000002": {"levels": {"DSA": ("L4", "Cleared")}, "tr": {"TR1": "Cleared"}, "bucket": "B", "score": "95"}})
    only = saved(client, "phone\n9000000001", rank=False, placement=True, placement_sheet="synthetic-sheet-id", must_have="")
    assert rows(client, only)["items"][0]["coding_score"] == "88"
    text = "phone,tech_skills\n9000000001,Python\n9000000002,Python"
    ranked = saved(client, text, must_have="Python", placement=True, placement_sheet="synthetic-sheet-id")
    found = rows(client, ranked)["items"]
    assert found[0]["phone"] == "9000000002" and "L4" in found[0]["competency_levels"]


def test_placement_failure_keeps_analysis_and_reports_warning(client, monkeypatch):
    monkeypatch.setattr(integrations, "placement_available", lambda: True)
    monkeypatch.setattr(integrations, "load_placement", lambda value: (_ for _ in ()).throw(ValueError("No access")))
    doc = saved(client, rank=False, placement=True, placement_sheet="synthetic-sheet-id")
    assert doc["status"] == "done" and doc["warnings"]


def test_live_filters_distinguish_java_from_javascript_and_combine(client):
    doc = saved(client, "phone,technologies,num_external_projects\n9000000001,Java,3\n9000000002,JavaScript,1")
    exact = rows(client, doc, filters=[{"column": "technologies", "logic": "contains", "values": ["Java"], "match": "item"}])
    assert exact["total"] == 1 and exact["items"][0]["phone"] == "9000000001"
    combined = rows(client, doc, combine="OR", filters=[
        {"column": "technologies", "logic": "contains", "values": ["JavaScript"]},
        {"column": "num_external_projects", "logic": "num_ge", "low": 3}])
    assert combined["total"] == 2
    empty = rows(client, doc, filters=[{"column": "technologies", "logic": "contains", "values": []}])
    assert empty["ignored"]


def test_filter_lists_normalize_phones_and_technology_aliases(client):
    doc = saved(client, "phone,technologies\n9000000001,Node.js\n9000000002,Python")
    alias = rows(client, doc, filters=[{"column": "technologies", "values": ["nodejs"]}])
    assert alias["total"] == 1
    matching = rows(client, doc, filters=[{"column": "phone", "logic": "in_list", "values": ["+91 90000 00001"], "phone_mode": True}])
    assert matching["items"][0]["phone"] == "9000000001"
    upload = client.post(BASE + "/filter-list", headers=H, files={"file": ("values.txt", b"9000000001\n9000000002")}, data={"has_header": "false"})
    assert upload.status_code == 200 and upload.json()["values"] == ["9000000001", "9000000002"]


def test_filtered_exports_share_columns_and_json_is_not_truncated(client):
    doc = saved(client)
    long = "x" * 40000 + "END_OF_FULL_EVIDENCE"
    records = shortlisting_io.full_rows(client.db, doc["id"])
    records[0]["github_evidence_details"] = long
    shortlisting.save_row(client.db, doc["id"], records[0])
    query = {"filters": [{"column": "phone", "logic": "in_list", "values": ["9000000001"]}], "columns": ["phone", "name", "github_evidence_details"]}
    exported = client.post(f"{BASE}/{doc['id']}/export/json", headers=H, json=query)
    assert exported.status_code == 200
    assert exported.json()[0]["github_evidence_details"] == long
    excel = client.post(f"{BASE}/{doc['id']}/export/xlsx", headers=H, json=query)
    assert excel.status_code == 200
    sheet = load_workbook(io.BytesIO(excel.content)).active
    assert sheet.max_row == 2 and sheet.cell(2, 1).data_type == "s"
    assert sheet.cell(2, 1).value == "9000000001" and len(sheet.cell(2, 3).value) <= 32000
    csv = client.post(f"{BASE}/{doc['id']}/export/csv", headers=H, json=query)
    assert csv.status_code == 200 and "9000000002" not in csv.text


def test_incomplete_filters_cannot_be_exported(client):
    doc = saved(client)
    response = client.post(f"{BASE}/{doc['id']}/export/csv", headers=H, json={"filters": [{"column": "phone", "logic": "in_list", "values": []}]})
    assert response.status_code == 422


def test_gemini_assistance_receives_opt_in_and_keeps_rule_fallback(client, resumes, monkeypatch):
    fake = SimpleNamespace(max_calls=500)
    monkeypatch.setattr(integrations, "gemini_client", lambda max_calls: fake)
    original = shortlisting.extractor.process_resume
    seen = []
    def process(*args, **kwargs):
        seen.append(args[-1])
        args = (*args[:-1], None)
        item = original(*args, **kwargs)
        item.row["gemini_assist"] = "synthetic"
        return item
    monkeypatch.setattr(shortlisting.extractor, "process_resume", process)
    doc = start(client, use_gemini=True)
    assert doc["status"] == "done" and seen == [fake, fake]


def test_gemini_review_is_a_separate_persistent_ranking(client, monkeypatch):
    class Gemini:
        model = "synthetic"
        def generate_json(self, parts, schema):
            return {"fit_score": 75, "reason": "Relevant project", "strengths": "Python", "gaps": "Limited experience"}
    monkeypatch.setattr(gemini_fallback, "review_client", lambda: Gemini())
    doc = saved(client, must_have="Python")
    response = client.post(f"{BASE}/{doc['id']}/review", headers=H, json={"count": 2, "wanted": 1})
    assert response.status_code == 200
    refreshed = client.get(f"{BASE}/{doc['id']}", headers=H).json()
    assert refreshed["review_status"] == "done"
    reviewed = rows(client, doc, reviewed_only=True, sort="final_rank")["items"]
    assert len(reviewed) == 1 and reviewed[0]["final_rank"] == 1 and reviewed[0]["rank"] == 1
    assert reviewed[0]["gemini_reason"] == "Relevant project"


def test_progress_is_reused_and_source_runs_can_be_reranked(client, resumes, monkeypatch):
    first = start(client)
    assert first["reused"] == 0
    monkeypatch.setattr(shortlisting_download, "download", lambda url: pytest.fail("Resumed work downloaded again"))
    second = start(client)
    assert second["reused"] == 2
    third = start(client, text="", source_id=first["id"], analyse_resumes=False, must_have="Java")
    assert rows(client, third)["items"][0]["phone"] == "9000000002"
    assert rows(client, first)["items"][0]["phone"] == "9000000001"


def test_failed_run_can_resume_its_input_snapshot(client, resumes):
    doc = start(client)
    client.db.resume_shortlists.update_one({"_id": doc["id"]}, {"$set": {"status": "failed"}})
    response = client.post(f"{BASE}/{doc['id']}/resume", headers=H)
    assert response.status_code == 200
    assert client.get(f"{BASE}/{doc['id']}", headers=H).json()["status"] == "done"


def test_rejects_invalid_settings_before_network_work():
    with pytest.raises(ValueError):
        ShortlistInput(analyse_resumes=False, input_type="results", github=False, rank=False, placement=False)
    with pytest.raises(ValueError):
        ShortlistInput(weights={"experience": 0, "projects": 0, "github": 0, "certifications": 0, "listed": 0})


def test_modern_ocr_output_adapter_uses_text_and_confidences(monkeypatch):
    import pymupdf
    source = pymupdf.open()
    source.new_page()
    data = source.tobytes()
    source.close()
    result = SimpleNamespace(txts=("Python SQL",), scores=(0.99,), boxes=(((0, 0), (200, 0), (200, 20), (0, 20)),))
    monkeypatch.setattr(pdf_ocr, "_get_engine", lambda: lambda image: result)
    assert "Python SQL" in pdf_ocr.ocr_pdf_text(data, 1)
