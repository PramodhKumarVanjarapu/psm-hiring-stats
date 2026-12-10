from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, StringConstraints

from .. import interviews as tracker
from ..auth import admin, editor, viewer
from ..db import get_db
from ..normalize import job_key
from ..service import SaveBusy


def team_member(user=Depends(viewer)):
    if user["_id"] == "api-key":
        raise tracker.TrackerError(401, "Sign in with your team account to use the interview tracker.")


router = APIRouter(
    prefix="/api/v1/interviews", tags=["interview tracker"], dependencies=[Depends(team_member)],
)

Identifier = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.:\-]*$",
)]
JobIdentifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Round = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
NoteText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Revision = Annotated[int, Field(ge=1)]


class DriveFields(BaseModel):
    openings: Annotated[int, Field(ge=0)] | None = None
    status: Literal["Active", "Closed"]


class RoundSequence(BaseModel):
    rounds: Annotated[list[Round], Field(min_length=1, max_length=len(tracker.ROUND_OPTIONS))]


class ScheduleIn(BaseModel):
    job_id: JobIdentifier
    student_ids: Annotated[list[Identifier], Field(min_length=1, max_length=100)]
    round: Round
    scheduled_date: date


class PhoneCandidateLookup(BaseModel):
    phone_numbers: Annotated[str, StringConstraints(min_length=1, max_length=8000)]


class AttemptEdit(BaseModel):
    revision: Revision
    attendance: Literal["Scheduled", "Attended", "No-show", "Postponed", "Cancelled"]
    result: Literal["Result pending", "Selected for next round", "Selected", "On hold", "Rejected"] | None = None
    next_round: Round | None = None
    feedback: NoteText | None = None
    rejection_reason: NoteText | None = None



class GridRoundEdit(BaseModel):
    attempt_id: str
    status: Literal["Scheduled", "Result pending", "Selected", "On hold", "Rejected", "No-show", "Postponed", "Cancelled"]


class GridApplicationEdit(BaseModel):
    application_id: str
    revision: Revision
    rounds: list[GridRoundEdit]
    final_outcome: Literal["Pending", "Hired", "Not hired"] | None = None


class GridApplicationEdits(BaseModel):
    items: Annotated[list[GridApplicationEdit], Field(min_length=1)]


class OutcomeIn(BaseModel):
    revision: Revision
    outcome: Literal["Hired", "Not hired"]
    note: NoteText | None = None


@router.get("/students")
def list_students(q: str = "", limit: int = Query(50, ge=1, le=100), skip: int = Query(0, ge=0)):
    return tracker.students(get_db(), q, limit, skip)


@router.get("/students/{sid}")
def student_profile(sid: Identifier):
    return tracker.student_profile(get_db(), sid)


@router.get("/drives")
def list_drives():
    return tracker.drives(get_db())


@router.get("/round-options")
def round_options():
    return [{"id": identifier, "label": label} for identifier, label in tracker.ROUND_OPTIONS.items()]


@router.get("/drives/{jid}")
def drive_profile(jid: JobIdentifier):
    return tracker.drive_profile(get_db(), jid)


@router.put("/drives/{jid}", dependencies=[Depends(editor)])
def update_drive(jid: JobIdentifier, body: DriveFields):
    try:
        return tracker.save_drive(get_db(), jid, body.model_dump())
    except SaveBusy as exc:
        raise tracker.TrackerError(409, str(exc)) from exc


@router.put("/drives/{jid}/round-sequence", dependencies=[Depends(editor)])
def update_round_sequence(jid: JobIdentifier, body: RoundSequence):
    try:
        return tracker.configure_rounds(get_db(), jid, body.rounds)
    except SaveBusy as exc:
        raise tracker.TrackerError(409, str(exc)) from exc


@router.delete("/drives/{jid}", dependencies=[Depends(admin)])
def reset_drive(jid: JobIdentifier, confirm: bool = False):
    if not confirm:
        raise tracker.TrackerError(400, "Confirm the reset to clear this drive's interviews and settings.")
    try:
        return tracker.reset_drive(get_db(), jid)
    except SaveBusy as exc:
        raise tracker.TrackerError(409, str(exc)) from exc


@router.get("/drives/{jid}/candidates")
def drive_candidates(jid: JobIdentifier, q: str = "", limit: int = Query(50, ge=1, le=100),
                     skip: int = Query(0, ge=0)):
    return tracker.students(get_db(), q, limit, skip, jid)


@router.post("/drives/{jid}/candidates/lookup", dependencies=[Depends(editor)])
def lookup_drive_candidates(jid: JobIdentifier, body: PhoneCandidateLookup):
    return tracker.candidates_by_phone(get_db(), jid, body.phone_numbers)


@router.post("/schedule")
def schedule(body: ScheduleIn, user=Depends(editor)):
    try:
        return tracker.schedule(get_db(), body.job_id, body.student_ids, body.round, body.scheduled_date.isoformat(), user)
    except SaveBusy as exc:
        raise tracker.TrackerError(409, str(exc)) from exc


@router.delete("/applications/{application_id}", dependencies=[Depends(editor)])
def remove_application(application_id: str, revision: Revision, confirm: bool = False):
    if not confirm:
        raise tracker.TrackerError(400, "Confirm deletion of the application and its interviews.")
    return tracker.delete_application(get_db(), application_id, revision)


@router.get("/applications/{application_id}/attempts/{attempt_id}")
def attempt_detail(application_id: str, attempt_id: str):
    return tracker.get_attempt(get_db(), application_id, attempt_id)


@router.put("/applications/{application_id}/attempts/{attempt_id}")
def update_attempt(application_id: str, attempt_id: str, body: AttemptEdit, user=Depends(editor)):
    values = body.model_dump(exclude={"revision"})
    try:
        return tracker.update_attempt(get_db(), application_id, attempt_id, body.revision, values, user)
    except SaveBusy as exc:
        raise tracker.TrackerError(409, str(exc)) from exc


@router.delete("/applications/{application_id}/attempts/{attempt_id}", dependencies=[Depends(editor)])
def remove_attempt(application_id: str, attempt_id: str, revision: Revision, confirm: bool = False):
    if not confirm:
        raise tracker.TrackerError(400, "Confirm deletion of this interview attempt.")
    return tracker.delete_attempt(get_db(), application_id, attempt_id, revision)


@router.put("/applications/{application_id}/outcome")
def update_outcome(application_id: str, body: OutcomeIn, user=Depends(editor)):
    return tracker.set_outcome(get_db(), application_id, body.revision, body.outcome, body.note or None, user)


@router.get("/daily")
def daily(scheduled_date: date | None = None, job_id: JobIdentifier | None = None, company: Label | None = None,
          role: Label | None = None, round: Round | None = None, product: Label | None = None):
    return tracker.attempt_report(get_db(), (scheduled_date or tracker.today_ist()).isoformat(),
                                  job_id, company, role, round, product)


def require_drive(db, jkey: str):
    if not db.jobs.find_one({"_id": jkey}, {"_id": 1}) and not db.interview_applications.find_one({"job_id": jkey}, {"_id": 1}):
        raise tracker.TrackerError(404, "Job not found.")


@router.get("/drives/{jid}/rounds")
def drive_rounds(jid: JobIdentifier):
    db = get_db()
    require_drive(db, job_key(jid))
    return tracker.attempt_report(db, None, jid, None, None, None, None)


@router.put("/drives/{jid}/applications")
def update_drive_applications(jid: JobIdentifier, body: GridApplicationEdits, user=Depends(editor)):
    db = get_db()
    require_drive(db, job_key(jid))
    try:
        return tracker.update_application_grid(db, jid, [row.model_dump() for row in body.items], user)
    except SaveBusy as exc:
        raise tracker.TrackerError(409, str(exc)) from exc


@router.get("/funnel")
def funnel():
    return tracker.active_funnel(get_db())
