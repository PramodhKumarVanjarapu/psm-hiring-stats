"""Authenticated API for the resume shortlisting tool."""
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import shortlisting, shortlisting_integrations, shortlisting_io
from ..auth import editor, viewer
from ..db import get_db
from ..service import RunMismatch, SaveBusy
from ..shortlisting_models import CandidateInput, ResultQuery, ReviewInput, ShortlistInput

router = APIRouter(prefix="/api/v1/resume-shortlists", tags=["resume shortlisting"])


class SkillInput(BaseModel):
    job_description: str = Field(min_length=1, max_length=20000)


class ApplyInput(BaseModel):
    phones: list[str] = Field(min_length=1, max_length=500)
    priority: Literal["P1", "P2", "P3"]
    preview_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@router.get("/config", dependencies=[Depends(viewer)])
def config():
    return shortlisting_integrations.config()


@router.post("/preview", dependencies=[Depends(editor)])
def preview(body: CandidateInput):
    try:
        return shortlisting_io.parse_input(body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/import", dependencies=[Depends(editor)])
async def import_table(file: UploadFile = File(...)):
    from ..vendor.resume_tool.profile_filter import read_table
    data = await file.read(5_000_001)
    if len(data) > 5_000_000:
        raise HTTPException(422, "Keep the input file under 5 MB.")
    try:
        frame, notes = read_table(data, file.filename or "input.csv")
        if not 1 <= len(frame) <= 500:
            raise ValueError("Enter between 1 and 500 candidate rows.")
        return {"text": frame.to_csv(index=False), "columns": list(frame.columns), "rows": len(frame), "notes": notes}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/filter-list", dependencies=[Depends(editor)])
async def filter_list(file: UploadFile = File(...), column: str | None = Form(None), has_header: bool = Form(True)):
    from ..vendor.resume_tool.profile_filter import read_value_list
    data = await file.read(5_000_001)
    if len(data) > 5_000_000:
        raise HTTPException(422, "Keep filter lists under 5 MB.")
    try:
        loaded = read_value_list(data, file.filename or "list.txt", column, has_header)
        if loaded.error:
            raise ValueError(loaded.error)
        if len(loaded.values) > 5000:
            raise ValueError("Use at most 5,000 filter-list values.")
        return {"values": loaded.values, "columns": loaded.columns, "column": loaded.column, "notes": []}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/skills", dependencies=[Depends(editor)])
def skills(body: SkillInput):
    from ..vendor.resume_tool.jd_ranker import skills_from_jd
    from ..vendor.resume_tool.technology_matcher import TechnologyMatcher
    must, good = skills_from_jd(body.job_description, TechnologyMatcher())
    return {"must_have": ", ".join(must), "good_to_have": ", ".join(good)}


@router.post("", status_code=202)
def start(body: ShortlistInput, tasks: BackgroundTasks, user=Depends(editor)):
    try:
        doc = shortlisting.create(get_db(), body, user)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    tasks.add_task(shortlisting.run, get_db(), doc["id"])
    return doc


@router.get("", dependencies=[Depends(viewer)])
def recent(job_id: str | None = None, limit: int = Query(30, ge=1, le=100)):
    from ..normalize import job_key
    match = {"job_key": job_key(job_id)} if job_id else {}
    return [shortlisting.public(doc) for doc in get_db().resume_shortlists.find(match, {"inputs": 0, "inputs_data": 0})
            .sort("created_at", -1).limit(limit)]


@router.get("/{sid}", dependencies=[Depends(viewer)])
def get(sid: str):
    try:
        return shortlisting.get(get_db(), sid)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/{sid}/results", dependencies=[Depends(viewer)])
def results(sid: str, limit: int = Query(100, ge=1, le=500), skip: int = Query(0, ge=0)):
    try:
        return shortlisting.results(get_db(), sid, limit, skip)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/{sid}/query", dependencies=[Depends(viewer)])
def query(sid: str, body: ResultQuery):
    try:
        doc = shortlisting.get(get_db(), sid)
        found = shortlisting_io.query_rows(shortlisting_io.full_rows(get_db(), sid), doc, body)
        return {"total": len(found["rows"]), "items": [
            {key: shortlisting.bounded_evidence(value) for key, value in row.items()}
            for row in found["rows"][body.skip:body.skip + body.limit]],
            **{key: found[key] for key in ("columns", "available_columns", "ignored", "notes", "per_filter")}}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/{sid}/resume")
def resume(sid: str, tasks: BackgroundTasks, user=Depends(editor)):
    try:
        doc = shortlisting.resume(get_db(), sid, user)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    tasks.add_task(shortlisting.run, get_db(), sid)
    return doc


@router.post("/{sid}/review")
def review(sid: str, body: ReviewInput, tasks: BackgroundTasks, user=Depends(editor)):
    try:
        doc = shortlisting.request_review(get_db(), sid, body, user)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    tasks.add_task(shortlisting.run_review, get_db(), sid)
    return doc


@router.post("/{sid}/export/{kind}", dependencies=[Depends(viewer)])
def export_filtered(sid: str, kind: Literal["csv", "xlsx", "json"], body: ResultQuery):
    try:
        doc = shortlisting.get(get_db(), sid)
        found = shortlisting_io.query_rows(shortlisting_io.full_rows(get_db(), sid), doc, body)
        if found["ignored"]:
            raise ValueError("Fix incomplete filters before exporting: " + "; ".join(found["ignored"]))
        content, media = shortlisting_io.export_rows(found["rows"], found["columns"], kind, body.excel_phone)
        return Response(content, media_type=media, headers={
            "Content-Disposition": f'attachment; filename="resume-shortlist-{sid}.{kind}"'})
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/{sid}/export.csv", dependencies=[Depends(viewer)])
def export(sid: str, top_only: bool = False):
    import csv
    import io
    try:
        doc = shortlisting.get(get_db(), sid)
        rows = shortlisting.results(get_db(), sid, 500, 0)["items"]
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    if top_only:
        rows = [row for row in rows if row.get("rank", 501) <= doc["top_n"]]
    columns = ["rank", "name", "phone", "score", "must_have_matched", "in_experience", "in_projects",
               "in_github", "only_listed", "missing_skills", "good_to_have", "num_external_projects",
               "external_projects", "resume_project_categories", "resume_link", "status", "error_stage", "error", "warnings"]
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        safe = {key: "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r"))
                else value for key, value in row.items()}
        writer.writerow(safe)
    return Response(output.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="resume-shortlist-{sid}.csv"'})


@router.post("/{sid}/apply")
def apply(sid: str, body: ApplyInput, user=Depends(editor)):
    try:
        return shortlisting.apply(get_db(), sid, body, user)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (RunMismatch, SaveBusy) as exc:
        raise HTTPException(409, str(exc)) from exc
