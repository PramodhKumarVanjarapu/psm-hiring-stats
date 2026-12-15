from contextlib import contextmanager
from typing import Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import Response

from .. import queries, sharing
from ..analysis import runner
from ..auth import admin, editor, viewer
from ..db import get_db
from ..normalize import job_key
from ..schemas import (JobPatch, JobRemarksEdit, ManualStageEdit, RunIn, SharingCandidatesIn,
                       SharingConfirmation, SharingReuseIn, StageUpload)
from ..service import IdentityClash, RunMismatch, SaveBusy, refresh_shared_profiles, save_run, set_candidate_stage, write_lock
from ..stage_upload import add_batch_candidates, stage_upload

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
               limit: int = Query(100, ge=1, le=5000), skip: int = Query(0, ge=0),
               sharing_batch: int | None = Query(None, ge=1)):
    f = _filters(stage, label, category, bucket, furthest_stage, q)
    return queries.job_candidates(get_db(), job_id, limit=limit, skip=skip, sharing_batch=sharing_batch, **f)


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


@router.post("/jobs/{job_id}/stage-upload")
def upload_candidate_stage(job_id: str, body: StageUpload, user=Depends(editor)):
    try:
        return stage_upload(get_db(), job_id, body.stage, body.text, body.default_status, body.preview_token,
                            body.batch_number, user, body.batch_destination, body.upload_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (SaveBusy, RunMismatch) as exc:
        raise HTTPException(409, str(exc)) from exc


def _sharing_job(db, jid: str) -> dict:
    job = db.jobs.find_one({"_id": job_key(jid)})
    if not job:
        raise HTTPException(404, "Job not found.")
    return job


@contextmanager
def _sharing_edit(jid: str):
    db = get_db()
    try:
        with write_lock(db):
            yield db, _sharing_job(db, jid)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (SaveBusy, RunMismatch) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/jobs/{job_id}/sharing-batches", dependencies=[Depends(viewer)])
def sharing_batches(job_id: str):
    db = get_db()
    return sharing.job_batches(db, _sharing_job(db, job_id))


@router.post("/jobs/{job_id}/sharing-batches")
def start_sharing_batch(job_id: str, new_batch: bool = False, user=Depends(editor)):
    with _sharing_edit(job_id) as (db, job):
        batch = sharing.create_draft(db, job, user, force_new=new_batch)
        if not job.get("sharing_initialized"):
            refresh_shared_profiles(db, job)
        return sharing.public_batch(batch)


@router.delete("/jobs/{job_id}/sharing-batches/{number}", dependencies=[Depends(editor)])
def remove_sharing_draft(job_id: str, number: int, confirm: bool = False, batch_id: str | None = None):
    if not confirm:
        raise HTTPException(400, "Confirm deletion of this draft batch.")
    with _sharing_edit(job_id) as (db, job):
        sharing.delete_draft(db, job, number, batch_id=batch_id)
        return {"deleted": True}


@router.post("/jobs/{job_id}/sharing-batches/{number}/candidates", dependencies=[Depends(editor)])
def add_sharing_candidates(job_id: str, number: int, body: SharingCandidatesIn, batch_id: str | None = None):
    with _sharing_edit(job_id) as (db, job):
        sharing.initialize(db, job)
        batch = sharing.get_batch(db, job, number, batch_id=batch_id)
        if body.text is not None:
            return add_batch_candidates(db, job, batch, body.text)
        return sharing.add_sp_matches(db, job, batch)


@router.post("/jobs/{job_id}/sharing-batches/{number}/reuse")
def reuse_sharing_screening(job_id: str, number: int, body: SharingReuseIn, batch_id: str | None = None, user=Depends(editor)):
    with _sharing_edit(job_id) as (db, job):
        sharing.initialize(db, job)
        batch = sharing.get_batch(db, job, number, batch_id=batch_id)
        return {"reused": sharing.reuse_screening(db, job, batch, body.student_id, user)}


@router.post("/jobs/{job_id}/sharing-batches/{number}/confirm")
def confirm_sharing_batch(job_id: str, number: int, body: SharingConfirmation, batch_id: str | None = None, user=Depends(editor)):
    with _sharing_edit(job_id) as (db, job):
        sharing.initialize(db, job)
        batch = sharing.get_batch(db, job, number, batch_id=batch_id)
        confirmed = sharing.confirm(db, job, batch, body.student_ids, body.shared_on, body.remarks, user)
        refresh_shared_profiles(db, job)
        return sharing.public_batch(confirmed)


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
                   furthest_stage: Optional[Stage] = None, q: Optional[str] = None,
                   sharing_batch: int | None = Query(None, ge=1)):
    f = _filters(stage, label, category, bucket, furthest_stage, q)
    text = queries.candidates_csv(get_db(), job_id, sharing_batch=sharing_batch, **f)
    name = f"{job_id.strip().replace(' ', '_')}_candidates.csv"
    return Response(text, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})
