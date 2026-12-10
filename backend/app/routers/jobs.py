from typing import Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import Response

from .. import queries
from ..analysis import runner
from ..auth import admin, editor, viewer
from ..db import get_db
from ..schemas import JobPatch, JobRemarksEdit, ManualStageEdit, RunIn, StageUpload
from ..service import IdentityClash, RunMismatch, SaveBusy, save_run, set_candidate_stage
from ..stage_upload import stage_upload

router = APIRouter(prefix="/api/v1", tags=["jobs"])
Stage = Literal["TA", "RS", "SC", "AS", "SP"]
Category = Literal["Academy", "Intensive", "External"]


@router.post("/runs", dependencies=[Depends(editor)])
def create_run(run: RunIn):
    """Save a run computed elsewhere (scripts). The React app uses /analyses instead."""
    try:
        return save_run(get_db(), run)
    except (SaveBusy, RunMismatch) as exc:
        raise HTTPException(409, str(exc))
    except IdentityClash as exc:
        raise HTTPException(409, f"{exc}. Please try saving again.")


@router.get("/jobs", dependencies=[Depends(viewer)])
def jobs(company: Optional[str] = None, search: Optional[str] = None,
         limit: int = Query(50, ge=1, le=500), skip: int = Query(0, ge=0)):
    return queries.list_jobs(get_db(), company, search, limit, skip)


@router.get("/jobs/{job_id}", dependencies=[Depends(viewer)])
def job(job_id: str):
    out = queries.get_job(get_db(), job_id)
    if not out:
        raise HTTPException(404, "Job not found.")
    return out


@router.patch("/jobs/{job_id}", dependencies=[Depends(editor)])
def patch_job(job_id: str, body: JobPatch):
    out = queries.update_job(get_db(), job_id, body.company, body.role)
    if not out:
        raise HTTPException(404, "Job not found.")
    return out


@router.post("/jobs/{job_id}/sync")
def sync_job(job_id: str, tasks: BackgroundTasks, user=Depends(editor)):
    db = get_db()
    try:
        analysis = runner.create_job_sync(db, job_id, user)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    tasks.add_task(runner.run_analysis, db, analysis["id"])
    return analysis


@router.delete("/jobs/{job_id}", dependencies=[Depends(admin)])
def remove_job(job_id: str, confirm: bool = False):
    if not confirm:
        raise HTTPException(400, "Add ?confirm=true to delete this job, its history and its interviews.")
    try:
        out = queries.delete_job(get_db(), job_id)
    except SaveBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    if not out:
        raise HTTPException(404, "Job not found.")
    return out


@router.get("/jobs/{job_id}/runs", dependencies=[Depends(viewer)])
def runs(job_id: str):
    return queries.job_runs(get_db(), job_id)


def _filters(stage, label, category, bucket, furthest_stage, q):
    if label and not stage:
        raise HTTPException(400, "label needs a stage, e.g. ?stage=RS&label=P1")
    return {"stage": stage, "label": label, "category": category, "bucket": bucket,
            "furthest": furthest_stage, "q": q}


@router.get("/jobs/{job_id}/candidates", dependencies=[Depends(viewer)])
def candidates(job_id: str, stage: Optional[Stage] = None, label: Optional[str] = None,
               category: Optional[Category] = None, bucket: Optional[str] = None,
               furthest_stage: Optional[Stage] = None, q: Optional[str] = None,
               limit: int = Query(100, ge=1, le=5000), skip: int = Query(0, ge=0)):
    f = _filters(stage, label, category, bucket, furthest_stage, q)
    return queries.job_candidates(get_db(), job_id, limit=limit, skip=skip, **f)


@router.patch("/jobs/{job_id}/candidates/{student_id}/stage", dependencies=[Depends(editor)])
def patch_candidate_stage(job_id: str, student_id: str, body: ManualStageEdit):
    try:
        return set_candidate_stage(get_db(), job_id, student_id, body.stage, body.value)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except SaveBusy as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/jobs/{job_id}/stage-upload", dependencies=[Depends(editor)])
def upload_candidate_stage(job_id: str, body: StageUpload):
    try:
        return stage_upload(get_db(), job_id, body.stage, body.text, body.default_status, body.preview_token)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (SaveBusy, RunMismatch) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.patch("/jobs/{job_id}/remarks", dependencies=[Depends(editor)])
def patch_job_remarks(job_id: str, body: JobRemarksEdit):
    try:
        return queries.update_job_remarks(get_db(), job_id, body.remarks, body.previous)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (SaveBusy, RunMismatch) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/jobs/{job_id}/candidates.csv", dependencies=[Depends(viewer)])
def candidates_csv(job_id: str, stage: Optional[Stage] = None, label: Optional[str] = None,
                   category: Optional[Category] = None, bucket: Optional[str] = None,
                   furthest_stage: Optional[Stage] = None, q: Optional[str] = None):
    f = _filters(stage, label, category, bucket, furthest_stage, q)
    text = queries.candidates_csv(get_db(), job_id, **f)
    name = f"{job_id.strip().replace(' ', '_')}_candidates.csv"
    return Response(text, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})
