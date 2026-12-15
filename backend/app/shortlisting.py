"""Persistent resume analysis and explainable job-skill ranking."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import re
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from urllib.parse import urlsplit

from .normalize import as_utc, job_key, norm_mobile, now_utc
from . import shortlisting_integrations as integrations
from .shortlisting_io import full_rows, number, pack, parse_input, row_key, unpack
from .shortlisting_models import ShortlistInput
from .vendor.resume_tool import app as extractor
from .vendor.resume_tool import assessment_sheet, candidate_ranker, gemini_fallback, github_enricher, jd_ranker
from .vendor.resume_tool.project_extractor import ProjectExtractor
from .vendor.resume_tool.section_detector import SectionDetector
from .vendor.resume_tool.technology_matcher import DictionaryError, EngineUnavailable, TechnologyMatcher

log = logging.getLogger("analytics-api")
MAX_CANDIDATES = 500
RESULT_FIELDS = (
    "phone", "resume_link", "status", "error_stage", "error", "warnings", "technologies",
    "tech_skills", "tech_projects", "tech_experience", "tech_internships", "tech_certifications",
    "tech_achievements", "num_external_projects", "external_projects", "internal_projects",
    "resume_project_categories", "projects_summary", "experience_summary", "internship_summary",
    "github_profile", "github_tech_stack", "github_status", "github_notes", "project_categories",
    "projects_json", "technology_matches", "sections_metadata",
)


def bounded_evidence(value, limit: int = 32000):
    """Keep evidence JSON valid when an unusually large resume exceeds the cell budget."""
    if not isinstance(value, str) or len(value) <= limit:
        return value
    try:
        data = json.loads(value)
    except ValueError:
        return value[:limit - 18] + "\n[Text shortened]"
    if isinstance(data, list):
        removed = 0
        while data and len(json.dumps([*data, {"truncated_entries": removed}], ensure_ascii=False)) > limit:
            data.pop()
            removed += 1
        return json.dumps([*data, {"truncated_entries": removed}], ensure_ascii=False)
    if isinstance(data, dict):
        # The project extractor exports a dictionary containing its projects list.
        lists = [v for v in data.values() if isinstance(v, list)]
        data["truncated"] = True
        while lists and len(json.dumps(data, ensure_ascii=False)) > limit:
            largest = max(lists, key=lambda rows: len(json.dumps(rows, ensure_ascii=False)))
            if not largest:
                break
            largest.pop()
        encoded = json.dumps(data, ensure_ascii=False)
        return encoded if len(encoded) <= limit else json.dumps({"truncated": True})
    return json.dumps({"truncated": True})


def parse_candidates(text: str) -> dict:
    """Read named CSV/TSV columns or phone/link lines; reject ambiguous identities."""
    text = text.lstrip("\ufeff").strip()
    lines = text.splitlines()
    first = next((line for line in lines if line.strip()), "")
    delimiter = "\t" if "\t" in first else ","
    try:
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=delimiter, strict=True))
    except csv.Error as exc:
        raise ValueError("Could not read the CSV. Check its quotes and separators.") from exc
    if not rows:
        raise ValueError("Paste candidates or upload a CSV with phone and resume-link columns.")
    header = [re.sub(r"[^a-z0-9]", "", value.lower()) for value in rows[0]]
    phone_index = next((i for i, col in enumerate(header) if col in {
        "phone", "mobile", "phonenumber", "mobilenumber", "studentmobilenumber", "contact", "contactnumber"}), None)
    link_index = next((i for i, col in enumerate(header) if col in {
        "resume", "resumelink", "resumeurl", "cv", "cvlink", "link", "url"}), None)
    name_index = next((i for i, col in enumerate(header) if col in {"name", "fullname", "studentname", "candidatename"}), None)
    entries = []
    if phone_index is not None and link_index is not None:
        for line, row in enumerate(rows[1:], 2):
            if not any(value.strip() for value in row):
                continue
            def cell(index):
                return row[index].strip() if index is not None and index < len(row) else ""
            entries.append((line, cell(phone_index), cell(link_index), cell(name_index)))
    elif phone_index is not None or link_index is not None:
        raise ValueError("The CSV needs both a phone/mobile column and a resume/resume_link column.")
    else:
        entries = [(i, phone, link, "") for i, line in enumerate(lines, 1)
                   for phone, link in extractor.parse_pasted(line)]
    if not 1 <= len(entries) <= MAX_CANDIDATES:
        raise ValueError(f"Enter between 1 and {MAX_CANDIDATES} candidate rows.")
    found = {}
    duplicates = 0
    for line, raw_phone, link, name in entries:
        phone = norm_mobile(raw_phone)
        if not phone or extractor.phone_warning(raw_phone):
            raise ValueError(f"Row {line}: enter a valid 10-digit mobile number (country prefix is allowed).")
        try:
            url = urlsplit(link)
            valid = url.scheme in {"http", "https"} and url.hostname and not url.username and not url.password
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(f"Row {line}: enter an HTTP or HTTPS resume link.")
        if phone in found:
            if found[phone]["resume_link"] != link:
                raise ValueError(f"Row {line}: this mobile has two different resumes. Keep one link per candidate.")
            duplicates += 1
            continue
        found[phone] = {"phone": phone, "resume_link": link, "name": name[:200]}
    return {"candidates": list(found.values()), "duplicates": duplicates}


def requirements(must_text: str, good_text: str, description: str = "") -> dict:
    matcher = TechnologyMatcher()
    if not must_text.strip() and description.strip():
        must, good = jd_ranker.skills_from_jd(description, matcher)
        must_text = ", ".join(must)
        if not good_text.strip():
            good_text = ", ".join(good)
    must, unknown_must = jd_ranker.parse_skills(must_text, matcher)
    good, unknown_good = jd_ranker.parse_skills(good_text, matcher)
    unknown = list(dict.fromkeys([*unknown_must, *unknown_good]))
    if unknown:
        raise ValueError("Skills not in the dictionary: " + ", ".join(unknown) + ". Use recognised technology names.")
    if not must:
        raise ValueError("Add at least one must-have skill, or a job description containing recognised technologies.")
    return {"must": [list(group) for group in must], "good": [list(group) for group in good]}


def public(doc: dict) -> dict:
    return {"id": doc["_id"], "options": doc.get("options", {}), **{key: doc.get(key) for key in (
        "title", "job_id", "status", "message", "total", "completed", "succeeded", "failed",
        "created_by", "created_at", "updated_at", "must", "good", "github", "top_n", "duplicates",
        "reused", "warnings", "review_status", "review_message", "review_completed", "review_wanted")}}


def create(db, body, user: dict) -> dict:
    if not isinstance(body, ShortlistInput):
        body = ShortlistInput.model_validate(vars(body))
    if body.source_id:
        source = get(db, body.source_id)
        if source["status"] not in {"done", "failed"}:
            raise ValueError("Wait for the source run to finish before using its results.")
        rows = full_rows(db, body.source_id)
        if not rows:
            raise ValueError("The source run has no saved candidates yet.")
        parsed = {"candidates": rows, "duplicates": 0}
    else:
        parsed = parse_input(body)
    skills = requirements(body.must_have, body.good_to_have, body.job_description) if body.rank or body.advanced_ranking else {"must": [], "good": []}
    job = None
    if body.job_id and body.job_id.strip():
        job = db.jobs.find_one({"_id": job_key(body.job_id)})
        if not job:
            raise LookupError("Job not found. Choose an existing job or leave Job ID empty.")
    if body.github and body.scan_method != "clone" and not integrations.github_tokens():
        raise ValueError("GitHub analysis needs GITHUB_TOKEN configured on the backend.")
    if body.github and body.scan_method in {"clone", "hybrid"} and not github_enricher.git_available():
        raise ValueError("This scan method needs Git installed on the backend. Choose GitHub API instead.")
    if body.use_gemini and integrations.gemini_client(body.gemini_max_calls) is None:
        raise ValueError("Gemini assistance needs GEMINI_API_KEY configured on the backend.")
    if body.placement:
        integrations.sheet_id(body.placement_sheet)
        if not integrations.placement_available():
            raise ValueError("Placement mapping needs the Google service account configured on the backend.")
    # Catch dictionary/engine configuration mistakes before queuing network work.
    try:
        configured_matcher = TechnologyMatcher(engine=body.engine, extra_technologies=extractor.parse_extra_technologies(body.extra_technologies))
        if body.relevance_requirements.strip():
            candidate_ranker.normalize_requirements([(line, True) for line in body.relevance_requirements.splitlines() if line.strip()], configured_matcher)
    except (DictionaryError, EngineUnavailable) as exc:
        raise ValueError(str(exc)) from exc
    now = now_utc()
    doc = {"_id": secrets.token_hex(16), "title": body.title.strip() or "Resume shortlist",
           "job_id": job["job_id"] if job else None, "job_key": job["_id"] if job else None,
           "status": "queued", "message": "Waiting to start", "total": len(parsed["candidates"]),
           "completed": 0, "succeeded": 0, "failed": 0, "github": body.github, "top_n": body.top_n,
           "duplicates": parsed["duplicates"], "inputs_data": pack(parsed["candidates"]), **skills,
           "options": body.model_dump(exclude={"text"}), "reused": 0, "warnings": [],
           "created_by": user["_id"], "created_at": now, "updated_at": now}
    if len(doc["inputs_data"]) > 14_000_000:
        raise ValueError("The input snapshot is too large. Split it into smaller runs.")
    db.resume_shortlists.insert_one(doc)
    return public(doc)


def _set(db, sid: str, **fields) -> None:
    db.resume_shortlists.update_one({"_id": sid, "status": {"$ne": "failed"}},
                                  {"$set": {**fields, "updated_at": now_utc()}})


def process_candidate(candidate: dict, options: dict | None = None, gemini=None):
    from .shortlisting_download import download
    options = options or {}
    matcher = TechnologyMatcher(engine=options.get("engine", "regex"),
        extra_technologies=extractor.parse_extra_technologies(options.get("extra_technologies", "")))
    return extractor.process_resume(candidate["phone"], candidate["resume_link"], SectionDetector(),
        matcher if options.get("run_tech", True) else None,
        ProjectExtractor(matcher) if options.get("run_projects", True) else None,
        extractor.parse_blocked_accounts(options.get("blocked_accounts", "")), gemini, download_fn=download)


def item_from_row(row: dict, text: str = "", profiles=None, repo_links=None):
    combined = {key: "" for key in extractor.ALL_COLUMNS}
    combined.update(row)
    combined["status"] = combined["status"] or "ok"
    try:
        projects = json.loads(combined.get("projects_json") or "null")
    except (TypeError, ValueError):
        projects = None
    username = extractor.github_username(combined.get("github_profile"))
    return extractor.Processed(combined, text=text, profiles=profiles if profiles is not None else [username] if username else [],
        project_result=projects, repo_links=repo_links or [], result=SectionDetector().detect(text) if text else None)


def save_row(db, sid: str, row: dict) -> None:
    """Keep full evidence separately from bounded on-screen/spreadsheet summaries."""
    if not db.resume_shortlists.find_one({"_id": sid}, {"_id": 1}):
        return
    row = {key: value for key, value in row.items() if key not in {"_id", "shortlist_id", "full_data"}}
    key = row.setdefault("row_id", row_key(row))
    full = pack(row)
    if len(full) > 14_000_000:
        raise ValueError("A candidate's extracted evidence is too large to store.")
    summary = {key: bounded_evidence(value) for key, value in row.items()
               if not key.startswith(("_", "$")) and "." not in key}
    legacy = db.resume_shortlist_results.find_one({"shortlist_id": sid, "row_id": {"$exists": False},
        "phone": row.get("phone", ""), "resume_link": row.get("resume_link", "")}, {"_id": 1})
    identity = legacy["_id"] if legacy else f"{sid}:{key}"
    db.resume_shortlist_results.replace_one({"_id": identity},
        {**summary, "_id": identity, "shortlist_id": sid, "full_data": full}, upsert=True)


def extraction_key(candidate: dict, options: dict) -> str:
    settings = {key: options.get(key) for key in ("engine", "extra_technologies", "run_tech", "run_projects", "blocked_accounts", "use_gemini")}
    settings["gemini_model"] = os.environ.get("GEMINI_MODEL") if options.get("use_gemini") else ""
    return hashlib.sha256(json.dumps([candidate.get("phone"), candidate.get("resume_link"), settings], sort_keys=True).encode()).hexdigest()


def checkpoint_item(db, candidate: dict, options: dict, gemini):
    key = extraction_key(candidate, options)
    cached = db.resume_extractions.find_one({"_id": key, "expires_at": {"$gt": now_utc()}}) if options.get("reuse_progress", True) else None
    if cached:
        data = unpack(cached["data"])
        return item_from_row(data["row"], data.get("text", ""), data.get("profiles"), data.get("repo_links")), True
    item = process_candidate(candidate, options, gemini)
    if item.row["status"] in {"ok", "partial"} and "gemini:projects_failed" not in str(item.row.get("warnings", "")):
        data = pack({"row": item.row, "text": item.text, "profiles": item.profiles, "repo_links": item.repo_links})
        if len(data) < 14_000_000:
            db.resume_extractions.replace_one({"_id": key}, {"_id": key, "data": data,
                "expires_at": now_utc() + timedelta(days=7)}, upsert=True)
    return item, False


def run(db, sid: str) -> None:
    """Process in a background thread, checkpoint each result, then rank readable resumes."""
    doc = db.resume_shortlists.find_one_and_update(
        {"_id": sid, "status": "queued"},
        {"$set": {"status": "running", "message": "Reading resumes", "updated_at": now_utc()}})
    if not doc:
        return
    heartbeat_stop = threading.Event()
    def heartbeat():
        while not heartbeat_stop.wait(30):
            _set(db, sid)
    pulse = threading.Thread(target=heartbeat, daemon=True)
    pulse.start()
    try:
        options = doc.get("options") or ShortlistInput(text="", github=doc.get("github", False)).model_dump()
        inputs = unpack(doc["inputs_data"]) if doc.get("inputs_data") else doc.get("inputs", [])
        for i, row in enumerate(inputs):
            row.setdefault("row_id", row_key(row, i))
        gemini = integrations.gemini_client(options.get("gemini_max_calls", 500)) if options.get("use_gemini") else None
        items = []
        completed = succeeded = reused = 0
        existing = {row["row_id"]: row for row in full_rows(db, sid)}
        with ThreadPoolExecutor(max_workers=options.get("workers", 4)) as pool:
            futures = {}
            for candidate in inputs:
                saved = existing.get(candidate["row_id"])
                if options.get("analyse_resumes", True):
                    if saved and saved.get("status") in {"ok", "partial"} and options.get("reuse_progress", True):
                        future = pool.submit(lambda row: (item_from_row(row), True), saved)
                    else:
                        future = pool.submit(checkpoint_item, db, candidate, options, gemini)
                else:
                    future = pool.submit(lambda row: (item_from_row(row), False), candidate)
                futures[future] = candidate
            for future in as_completed(futures):
                candidate = futures[future]
                item, was_reused = future.result()
                item.row["row_id"] = candidate["row_id"]
                item.row["name"] = candidate.get("name", "")
                if options.get("include_raw") and item.text:
                    item.row["raw_text"] = item.text
                items.append(item)
                save_row(db, sid, item.row)
                completed += 1
                succeeded += item.row["status"] in {"ok", "partial"}
                reused += was_reused
                _set(db, sid, completed=completed, succeeded=succeeded, failed=completed - succeeded, reused=reused,
                     message=f"Read {completed} of {len(inputs)} resumes")
        # Keep input order as the stable tiebreaker for equally ranked candidates.
        by_key = {item.row["row_id"]: item for item in items}
        items = [by_key[candidate["row_id"]] for candidate in inputs]
        tokens = integrations.github_tokens()
        credentials = (github_enricher.GitHubCredentials(tuple(tokens), token_sources=tokens,
            max_parallel_requests=options.get("github_parallel_requests", 20)) if tokens else None)
        github_kwargs = dict(scan_method=options.get("scan_method", "api"), skip_forks=options.get("skip_forks", True),
            all_profiles=options.get("all_profiles", False), max_repos=options.get("max_repos", 100),
            initial_repo_budget=options.get("initial_repo_budget", 15), exhaustive=options.get("exhaustive_github", False),
            screening_threshold=options.get("technology_threshold", 60), min_matching_projects=options.get("min_matching_projects", 2))
        matcher = TechnologyMatcher(extra_technologies=extractor.parse_extra_technologies(options.get("extra_technologies", "")))
        repo_groups = []
        if options.get("relevance_requirements"):
            repo_groups = candidate_ranker.normalize_requirements(
                [(line, True) for line in options["relevance_requirements"].splitlines() if line.strip()], matcher)
        github_kwargs["required_groups"] = tuple(req.technologies for req in repo_groups) or tuple(tuple(group) for group in doc["must"])
        if doc["github"]:
            _set(db, sid, message="Checking GitHub project evidence")
            extractor.run_github(items, token=credentials, **github_kwargs,
                                 progress_cb=lambda done, total: _set(db, sid, message=f"GitHub: {done} of {total}"))
        if gemini is not None or doc["github"]:
            extractor.retry_network_failures(items, gemini=gemini, matcher=matcher,
                credentials=credentials if doc["github"] else None, github_kwargs=github_kwargs,
                on_status=lambda message: _set(db, sid, message=message))
        rows = [item.row for item in items]
        warnings = []
        people = None
        if options.get("placement"):
            _set(db, sid, message="Reading placement competency, TR, bucket and coding scores")
            try:
                people = integrations.load_placement(options.get("placement_sheet", ""))
                for row in rows:
                    row.update(assessment_sheet.describe(people.get(assessment_sheet.phone_key(row.get("phone")), {})))
            except Exception as exc:
                warnings.append("Placement data could not be added. Check sheet access and the three tab headers. " + type(exc).__name__)
        if options.get("rank", True):
            weights = dict(options.get("weights") or jd_ranker.DEFAULT_WEIGHTS)
            if not options.get("count_github", True):
                weights["github"] = 0
            ranked = jd_ranker.rank(rows, [tuple(g) for g in doc["must"]], [tuple(g) for g in doc["good"]], matcher, weights)
            if people is not None:
                ranked = assessment_sheet.apply(ranked, people, assessment_sheet.areas_for(doc["must"] + doc["good"]))
            by_identity = {extractor._candidate_key(row): row for row in rows}
            for result in ranked:
                by_identity[extractor._candidate_key(result)].update(result)
        if options.get("advanced_ranking"):
            requirements_ = tuple(candidate_ranker.Requirement(tuple(group), True) for group in doc["must"]) + tuple(
                candidate_ranker.Requirement(tuple(group), False) for group in doc["good"])
            priorities = candidate_ranker.rank_candidates(rows, requirements_, matcher,
                options["priority_weights"], options["technology_threshold"], options["min_matching_projects"])
            by_id = {row["row_id"]: row for row in rows}
            for position, result in enumerate(priorities, 1):
                by_id[result["row_id"]].update(result, priority_rank=position)
        for row in rows:
            save_row(db, sid, row)
        _set(db, sid, status="done", warnings=warnings,
             message="Ready to review" if succeeded else "No readable resumes; check the errors below")
        db.resume_shortlists.update_one({"_id": sid}, {"$unset": {"inputs": ""}})
    except Exception:
        log.exception("Resume shortlist %s failed", sid)
        _set(db, sid, status="failed", message="Processing stopped. Completed candidates are saved below; start a new run to retry.")
    finally:
        heartbeat_stop.set()
        pulse.join(timeout=1)


def get(db, sid: str) -> dict:
    doc = db.resume_shortlists.find_one({"_id": sid}, {"inputs": 0, "inputs_data": 0})
    if not doc:
        raise LookupError("Resume shortlist not found.")
    if doc["status"] in {"queued", "running"} and now_utc() - as_utc(doc["updated_at"]) > timedelta(minutes=30):
        _set(db, sid, status="failed", message="Processing stopped or the server restarted. Start a new run to retry.")
        doc = db.resume_shortlists.find_one({"_id": sid}, {"inputs": 0, "inputs_data": 0})
    if doc.get("review_status") in {"queued", "running"} and now_utc() - as_utc(doc["updated_at"]) > timedelta(minutes=30):
        _set(db, sid, review_status="failed", review_message="The Gemini review stopped or the server restarted. Request the review again to retry.")
        doc = db.resume_shortlists.find_one({"_id": sid}, {"inputs": 0, "inputs_data": 0})
    return public(doc)


def results(db, sid: str, limit: int, skip: int) -> dict:
    get(db, sid)
    rows = list(db.resume_shortlist_results.find({"shortlist_id": sid}, {"_id": 0, "shortlist_id": 0, "full_data": 0}))
    rows.sort(key=lambda row: (number(row.get("rank")), row.get("phone", "")))
    return {"total": len(rows), "items": rows[skip:skip + limit]}


def resume(db, sid: str, user: dict) -> dict:
    get(db, sid)
    doc = db.resume_shortlists.find_one({"_id": sid})
    if doc["status"] != "failed":
        raise ValueError("Only a stopped run can be resumed.")
    if not doc.get("inputs_data") and not doc.get("inputs"):
        raise ValueError("The input snapshot is unavailable. Create a new run from the saved results.")
    updated = db.resume_shortlists.update_one({"_id": sid, "status": "failed"}, {"$set": {
        "status": "queued", "message": "Resuming saved progress", "updated_at": now_utc(), "resumed_by": user["_id"]}})
    if not updated.modified_count:
        raise ValueError("This run was already resumed.")
    return get(db, sid)


def request_review(db, sid: str, body, user: dict) -> dict:
    doc = get(db, sid)
    if doc["status"] != "done":
        raise ValueError("Wait for the run to finish before asking Gemini to review it.")
    if gemini_fallback.review_client() is None:
        raise ValueError("Gemini review needs GEMINI_API_KEY configured on the backend.")
    ranked = [row for row in full_rows(db, sid) if number(row.get("rank")) <= 500]
    if not ranked:
        raise ValueError("Rank candidates against job skills before requesting a Gemini review.")
    if body.wanted > body.count:
        raise ValueError("Gemini must read at least as many candidates as the requested shortlist size.")
    count = min(body.count, len(ranked))
    wanted = min(body.wanted, count)
    updated = db.resume_shortlists.update_one({"_id": sid, "status": "done", "review_status": {"$nin": ["queued", "running"]}},
        {"$set": {"review_status": "queued", "review_count": count, "review_wanted": wanted,
                  "review_completed": 0, "review_message": "Waiting for Gemini review", "reviewed_by": user["_id"],
                  "updated_at": now_utc()}})
    if not updated.modified_count:
        raise ValueError("A Gemini review is already running for this shortlist.")
    return get(db, sid)


def run_review(db, sid: str) -> None:
    doc = db.resume_shortlists.find_one_and_update({"_id": sid, "review_status": "queued"},
        {"$set": {"review_status": "running", "updated_at": now_utc()}})
    if not doc:
        return
    try:
        client = gemini_fallback.review_client()
        if client is None:
            raise ValueError("Gemini is not configured.")
        rows = full_rows(db, sid)
        ranked = sorted((row for row in rows if number(row.get("rank")) <= 500), key=lambda row: number(row.get("rank")))
        options = doc.get("options", {})
        job = options.get("job_description") or (
            "Must-have: " + ", ".join(" or ".join(group) for group in doc["must"]) +
            "\nGood-to-have: " + ", ".join(" or ".join(group) for group in doc["good"]))
        reviewed = extractor.review_with_gemini(client, ranked[:doc["review_count"]], rows, job,
            progress_cb=lambda done, total: _set(db, sid, review_completed=done, review_message=f"Gemini: {done} of {total} reviewed"),
            include_github=options.get("count_github", True))
        best = extractor.shortlist(reviewed, doc["review_wanted"])
        by_key = {extractor._candidate_key(row): row for row in rows}
        for row in rows:
            for key in (*extractor.REVIEW_COLUMNS[:6],):
                if key.startswith("gemini_") or key == "final_rank":
                    row.pop(key, None)
        for result in reviewed:
            by_key[extractor._candidate_key(result)].update(result)
        for result in best:
            by_key[extractor._candidate_key(result)]["final_rank"] = result["final_rank"]
        for row in rows:
            save_row(db, sid, row)
        failed = sum(str(row.get("gemini_reason", "")).startswith("Review failed") for row in reviewed)
        _set(db, sid, review_status="done", review_message=f"Reviewed {len(reviewed)} candidates; {failed} reviews failed.")
    except Exception:
        log.exception("Gemini review failed for shortlist %s", sid)
        _set(db, sid, review_status="failed", review_message="Gemini review stopped. Skill rankings are preserved; try again.")


def apply(db, sid: str, body, user: dict) -> dict:
    from .stage_upload import stage_upload
    doc = get(db, sid)
    if doc["status"] != "done":
        raise ValueError("Wait for the shortlist to finish before updating RS.")
    if not doc["job_id"]:
        raise ValueError("This shortlist is not linked to a job.")
    selected = list(dict.fromkeys(body.phones))
    rows = list(db.resume_shortlist_results.find({"shortlist_id": sid, "phone": {"$in": selected},
                                                 "rank": {"$exists": True}}))
    if len(rows) != len(selected):
        raise ValueError("Select only candidates with a completed ranking from this shortlist.")
    text = "mobile,status\n" + "\n".join(f"{phone},{body.priority}" for phone in selected)
    return stage_upload(db, doc["job_id"], "RS", text, default_status=None,
                        preview_token=body.preview_token, user=user)
