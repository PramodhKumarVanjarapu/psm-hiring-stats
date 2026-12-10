"""Interview history for the jobs and students in the latest analytics runs."""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from datetime import date, timedelta, timezone
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from .normalize import as_utc, job_key, norm_mobile, now_utc
from .service import write_lock

IST = timezone(timedelta(hours=5, minutes=30))
ATTENDANCE = ("Scheduled", "Attended", "No-show", "Postponed", "Cancelled", "Attendance unrecorded")
RESULTS = ("Result pending", "Selected for next round", "Selected", "On hold", "Rejected")
OUTCOMES = ("Pending", "Hired", "Not hired")
DEFAULT_ROUNDS = ("TR1", "TR2", "MR")
ROUND_OPTIONS = {
    "RESUME_SHORTLISTING": "Resume Shortlisting",
    "SCREENING": "Screening Round",
    "ASSESSMENT": "Assessment",
    "ASSIGNMENT1": "Assignment Round 1",
    "ASSIGNMENT2": "Assignment Round 2",
    "ASSIGNMENT3": "Assignment Round 3",
    "GROUP_DISCUSSION": "Group Discussion",
    "TR1": "Technical Round 1",
    "TR2": "Technical Round 2",
    "TR3": "Technical Round 3",
    "MR": "Managerial Round",
    "HR": "HR Round",
    "BEHAVIORAL": "Behavioral / Culture Fit Round",
    "CLIENT": "Client Round",
    "LEADERSHIP": "Leadership Round",
    "FINAL": "Final Round",
}
ROUND_ALIASES = {
    re.sub(r"[\s_-]+", "", value.upper()): identifier
    for identifier, label in ROUND_OPTIONS.items() for value in (identifier, label)
}
ROUND_ALIASES.update({"TRROUND1": "TR1", "TRROUND2": "TR2", "TRROUND3": "TR3", "MRROUND": "MR",
                      "MANAGERROUND": "MR", "ASSESSMENTROUND": "ASSESSMENT"})
ATTEMPT_FIELDS = ("attendance", "result", "next_round", "feedback", "rejection_reason")


class TrackerError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def today_ist() -> date:
    return now_utc().astimezone(IST).date()


def round_key(value: str) -> str:
    label = job_key(value)
    compact = re.sub(r"[\s_-]+", "", label)
    return ROUND_ALIASES.get(compact, label)


def _rounds(settings: dict) -> Sequence[str]:
    return settings.get("rounds", DEFAULT_ROUNDS)


def _drive_rounds(db, jid: str) -> Sequence[str]:
    return _rounds(db.interview_drives.find_one({"_id": jid}, {"rounds": 1}) or {})


def _get(collection, identifier: str, label: str) -> dict:
    doc = collection.find_one({"_id": identifier})
    if doc is None:
        raise TrackerError(404, f"{label} not found.")
    return doc


def _student_row(student: dict) -> dict:
    sid = student["_id"]
    return {"student_id": sid, "name": student.get("name") or sid,
            "product": student.get("product") or student.get("category") or "Unassigned"}


def _students_by_id(db, ids: list[str]) -> dict[str, dict]:
    found = {}
    for student in db.students.find({"$or": [{"_id": {"$in": ids}}, {"merged_from": {"$in": ids}}]}):
        found[student["_id"]] = student
        found.update({sid: student for sid in student.get("merged_from", [])})
    missing = [sid for sid in ids if sid not in found]
    found.update({s["_id"]: s for s in db.interview_students.find({"_id": {"$in": missing}})})
    return found


def _student_aliases(students) -> dict[str, str]:
    return {sid: student["_id"] for student in students
            for sid in [student["_id"], *student.get("merged_from", [])]}


def _primary_applications(documents, aliases: dict[str, str]) -> dict:
    existing = {}
    for doc in documents:
        sid = aliases.get(doc["student_id"], doc["student_id"])
        previous = existing.get(sid)
        rank = (doc["student_id"] != sid, doc["_id"])
        if previous is None or rank < (previous["student_id"] != sid, previous["_id"]):
            existing[sid] = doc
    return existing


def _applications_by_student(db, jid: str, aliases: dict[str, str], projection=None) -> dict:
    match = {"job_id": jid, "student_id": {"$in": list(aliases)}}
    return _primary_applications(db.interview_applications.find(match, projection), aliases)


def _job_candidate_ids(db, jid: str, aliases: dict[str, str]) -> set[str]:
    match = {"job_key": jid, "student_id": {"$in": list(aliases)}}
    return {aliases[sid] for sid in db.applications.distinct("student_id", match)}


def students(db, q: str, limit: int, skip: int, jid: str | None = None) -> dict:
    conditions = []
    if jid is not None:
        jid = job_key(jid)
        _get(db.jobs, jid, "Job")
        roster = db.applications.distinct("student_id", {"job_key": jid})
        conditions.append({"$or": [{"_id": {"$in": roster}}, {"merged_from": {"$in": roster}}]})
    if q.strip():
        rx = {"$regex": re.escape(q.strip()), "$options": "i"}
        conditions.append({"$or": [{"_id": rx}, {"name": rx}, {"user_ids": rx}]})
    flt = {"$and": conditions} if conditions else {}
    records = list(db.students.find(flt).sort([("name", 1), ("_id", 1)]).skip(skip).limit(limit))
    items = [_student_row(s) for s in records]
    if jid is not None:
        applications = _applications_by_student(db, jid, _student_aliases(records), {"attempts.audit": 0})
        rounds = _drive_rounds(db, jid)
        for item in items:
            item["schedulable_rounds"] = _schedulable_rounds(applications.get(item["student_id"]), rounds)
    return {"total": db.students.count_documents(flt), "items": items}


def candidates_by_phone(db, jid: str, phone_numbers: str) -> dict:
    jid = job_key(jid)
    _get(db.jobs, jid, "Job")
    settings = db.interview_drives.find_one({"_id": jid}) or {}
    if settings.get("status", "Active") != "Active":
        raise TrackerError(409, "Reopen this drive before checking candidates.")
    rounds = _rounds(settings)

    lines = [(i, line) for i, line in enumerate(phone_numbers.splitlines(), start=1) if line.strip()]
    if not 1 <= len(lines) <= 100:
        raise TrackerError(422, "Enter 1 to 100 phone numbers, one per line.")

    numbers = []
    for index, line in lines:
        compact = re.sub(r"[\s()-]", "", line)
        mobile = norm_mobile(compact) if re.fullmatch(r"(?:\+?91|0)?[0-9]{10}(?:\.0+)?", compact) else None
        numbers.append((index, mobile))
    found = {student["mobile"]: student for student in db.students.find({
        "mobile": {"$in": list({mobile for _, mobile in numbers if mobile})},
    })}
    aliases = _student_aliases(found.values())
    candidates = _job_candidate_ids(db, jid, aliases)
    applications = _applications_by_student(db, jid, aliases, {"attempts.audit": 0, "cleared_attempts": 0})

    seen = set()
    items = []
    for index, mobile in numbers:
        item = {"line": index, "phone": mobile, "candidate": None}
        student = found.get(mobile)
        if not mobile:
            item["status"] = "Invalid phone number"
        elif mobile in seen:
            item["status"] = "Duplicate number"
        elif student and (student["_id"] in candidates or student["_id"] in applications):
            sid = student["_id"]
            ready = _schedulable_rounds(applications.get(sid), rounds)
            item["status"] = "Matched" if ready else "No round ready to schedule"
            item["candidate"] = {**_student_row(student), "schedulable_rounds": ready}
        else:
            item["status"] = "Not a candidate for this job"
        if mobile:
            seen.add(mobile)
        items.append(item)
    return {"items": items}


def save_drive(db, jid: str, values: dict) -> dict:
    jid = job_key(jid)
    with write_lock(db):
        _get(db.jobs, jid, "Job")
        db.interview_drives.update_one({"_id": jid}, {"$set": values, "$setOnInsert": {"job_id": jid}}, upsert=True)
        return drives(db, jid)[0]


def configure_rounds(db, jid: str, proposed: list[str]) -> dict:
    jid = job_key(jid)
    rounds = [round_key(label) for label in proposed]
    if not rounds or any(label not in ROUND_OPTIONS for label in rounds):
        raise TrackerError(422, "Choose rounds from the standard list.")
    if len(set(rounds)) != len(rounds):
        raise TrackerError(422, "Each round can appear only once.")
    with write_lock(db):
        _get(db.jobs, jid, "Job")
        previous = _drive_rounds(db, jid)
        if list(previous) != rounds:
            docs = list(db.interview_applications.find({"job_id": jid}, {"attempts.audit": 0}))
            used = {label for doc in docs for label in _round_attempts(doc)}
            used_order = [label for label in previous if label in used]
            if [label for label in rounds if label in used_order] != used_order:
                raise TrackerError(409, "Keep rounds with interview history in their current relative order.")
            for doc in docs:
                existing = _schedulable_rounds(doc, previous)
                current = _current_attempt(doc, previous)
                if doc["final_outcome"] != "Pending" or not existing or not current or not current["next_round"]:
                    continue
                expected = existing[0]
                if (expected in previous and expected not in rounds) or existing != _schedulable_rounds(doc, rounds):
                    raise TrackerError(409, "Keep the next round already selected for a pending application.")
            db.interview_drives.update_one(
                {"_id": jid}, {"$set": {"rounds": rounds}, "$setOnInsert": {"job_id": jid}}, upsert=True,
            )
    return {"rounds": rounds}


def reset_drive(db, jid: str) -> dict:
    jid = job_key(jid)
    job_match = {"_id": jid}
    applications = {"job_id": jid}
    with write_lock(db):
        if not (db.jobs.find_one(job_match, {"_id": 1})
                or db.interview_applications.find_one(applications, {"_id": 1})):
            raise TrackerError(404, "Hiring drive not found.")
        deleted = db.interview_applications.delete_many(applications).deleted_count
        db.interview_drives.delete_one(job_match)
    return {"job_id": jid, "interview_applications_deleted": deleted}


def _drive_row(jid: str, job: dict | None, settings: dict, snapshot: dict | None = None) -> dict:
    details = job if job is not None else (snapshot or settings)
    return {
        "job_id": jid, "company": details.get("company"), "role": details.get("role"),
        "openings": settings.get("openings"), "has_job": job is not None,
        "status": settings.get("status", "Active") if job is not None else "Closed",
        "rounds": list(_rounds(settings)),
    }


def drives(db, jid: str | None = None) -> list[dict]:
    flt = {"job_id": job_key(jid)} if jid is not None else {}
    job_match = {"_id": job_key(jid)} if jid is not None else {}
    jobs = {job["_id"]: job for job in db.jobs.find(job_match, {"company": 1, "role": 1})}
    settings = {drive["_id"]: drive for drive in db.interview_drives.find(job_match)}
    counts: dict[str, Counter] = {}
    for group in db.interview_applications.aggregate([
        {"$match": flt},
        {"$group": {"_id": {"job_id": "$job_id", "outcome": "$final_outcome"}, "count": {"$sum": 1}}},
    ]):
        key = group["_id"]
        counts.setdefault(key["job_id"], Counter())[key["outcome"]] = group["count"]
    # An old tracker-only or deleted job stays accessible through its interview history.
    job_ids = jobs.keys() if jid is None else jobs.keys() | counts.keys()
    records = []
    for key in job_ids:
        snapshot = None
        if key not in jobs:
            historical = db.interview_applications.find_one({"job_id": key}, {"job_details": 1})
            snapshot = historical.get("job_details") if historical else None
        drive = _drive_row(key, jobs.get(key), settings.get(key, {}), snapshot)
        outcomes = counts.get(key, Counter())
        hired = outcomes["Hired"]
        hiring_outcome = "Hires confirmed" if hired else (
            "No hires yet" if drive["status"] == "Active" else "Closed without a hire"
        )
        openings = drive.get("openings")
        drive.update(
            active_applications=outcomes["Pending"], hired=hired, not_hired=outcomes["Not hired"],
            remaining_openings=max(0, openings - hired) if openings is not None else None,
            hiring_outcome=hiring_outcome,
        )
        records.append(drive)
    return sorted(records, key=lambda record: ((record["company"] or record["job_id"]).casefold(), record["job_id"]))


def _round_attempts(doc: dict) -> dict:
    return {round_key(attempt["round"]): attempt for attempt in doc["attempts"]}


def _current_attempt(doc: dict, rounds: Sequence[str]) -> dict | None:
    attempts = doc["attempts"]
    if not attempts:
        return None
    latest = attempts[-1]
    if round_key(latest["round"]) not in rounds:
        return latest
    # Keep older, out-of-order bookings in history without rolling the application backwards.
    by_round = _round_attempts(doc)
    return next(by_round[label] for label in reversed(rounds) if label in by_round)


def _attendance(attempt: dict, today: str) -> str:
    if attempt["attendance"] == "Scheduled" and attempt["scheduled_date"] < today:
        return "Attendance unrecorded"
    return attempt["attendance"]


def _current(doc: dict, attempt: dict | None, today: str, schedulable_rounds: list[str]) -> tuple[str | None, str]:
    if doc["final_outcome"] != "Pending":
        return round_key(attempt["round"]) if attempt else None, doc["final_outcome"]
    round_name = round_key(attempt["round"])
    attendance = _attendance(attempt, today)
    if attendance == "Scheduled":
        return round_name, "Scheduled"
    if attendance == "Postponed":
        return round_name, "Awaiting rescheduling"
    if attendance != "Attended":
        return round_name, "Awaiting follow-up"
    if attempt["result"] == "Selected for next round":
        if schedulable_rounds:
            return schedulable_rounds[0], "Awaiting scheduling"
        return round_name, "Awaiting follow-up"
    status = {
        "Result pending": "Awaiting results",
        "Selected": "Awaiting follow-up",
        "On hold": "On hold",
    }[attempt["result"]]
    return round_name, status


def _actor(user: dict) -> dict:
    return {"by": user["_id"], "at": now_utc()}


def _replace(db, doc: dict) -> None:
    """Commit the attempt, audit, and application outcome in one compare-and-swap."""
    revision = doc["revision"]
    doc["revision"] = revision + 1
    if not db.interview_applications.replace_one({"_id": doc["_id"], "revision": revision}, doc).matched_count:
        raise TrackerError(409, "This application changed. Reload it and try again.")


def _remaining_rounds(attempts: list[dict], rounds: Sequence[str]) -> list[str]:
    used = {round_key(attempt["round"]) for attempt in attempts}
    furthest = max((index for index, label in enumerate(rounds) if label in used), default=-1)
    return list(rounds[furthest + 1:])


def _next_round_options(doc: dict, attempt: dict, rounds: Sequence[str]) -> list[str]:
    attempts = doc["attempts"]
    if attempt is _current_attempt(doc, rounds):
        return _remaining_rounds(attempts, rounds)[:1]
    index = attempts.index(attempt)
    options = _remaining_rounds(attempts[:index + 1], rounds)
    current = round_key(attempt["round"])
    successor = next((round_key(a["round"]) for a in attempts[index + 1:] if round_key(a["round"]) != current), None)
    return [successor] if successor in options else []


def _schedulable_rounds(doc: dict | None, rounds: Sequence[str]) -> list[str]:
    if doc is None:
        return list(rounds[:1])
    if doc["final_outcome"] != "Pending":
        return []
    attempts = doc["attempts"]
    current = _current_attempt(doc, rounds)
    attendance = current["attendance"]
    if attendance == "Scheduled":
        return []
    if attendance == "Attended":
        if current["result"] != "Selected for next round" or not current["next_round"]:
            return []
        expected = round_key(current["next_round"])
        return [expected] if expected in _next_round_options(doc, current, rounds) else []

    round_name = round_key(current["round"])
    previous = attempts[:attempts.index(current)]
    if any(round_key(a["round"]) == round_name and a["attendance"] == "Attended" for a in previous):
        return []
    return [round_name]


def _schedule_check(doc: dict | None, round_name: str, scheduled_date: str, rounds: Sequence[str]) -> bool:
    if doc is None:
        if round_name not in rounds:
            raise TrackerError(422, "Choose a round configured for this drive.")
        if round_name != rounds[0]:
            first = ROUND_OPTIONS.get(rounds[0], rounds[0])
            raise TrackerError(409, f"Start this application with {first}.")
        return True
    if doc["final_outcome"] != "Pending":
        raise TrackerError(409, "The application is closed.")
    current = _current_attempt(doc, rounds)
    if (current["attendance"] == "Scheduled" and round_key(current["round"]) == round_name
            and current["scheduled_date"] == scheduled_date):
        return False
    choices = _schedulable_rounds(doc, rounds)
    if round_name not in choices:
        if any(round_key(a["round"]) == round_name for a in doc["attempts"]):
            raise TrackerError(409, f"{round_name} already has an interview for this application.")
        if current["attendance"] == "Scheduled":
            raise TrackerError(409, "Record attendance or postpone the existing scheduled attempt first.")
        if choices:
            raise TrackerError(409, f"Schedule {ROUND_OPTIONS.get(choices[0], choices[0])} for this application.")
        if current["result"] == "Selected for next round":
            options = _next_round_options(doc, current, rounds)
            if options:
                label = ROUND_OPTIONS.get(options[0], options[0])
                raise TrackerError(409, f"Update the interview result to select {label} before scheduling it.")
        raise TrackerError(409, "No round is ready to schedule for this application. Review the latest interview result.")
    if scheduled_date < current["scheduled_date"]:
        raise TrackerError(409, "The new slot must be on or after the previous attempt's date.")
    return True


def schedule(db, jid: str, student_ids: list[str], round_name: str, scheduled_date: str, user: dict) -> dict:
    with write_lock(db):
        return _schedule(db, jid, student_ids, round_name, scheduled_date, user)


def _schedule(db, jid: str, student_ids: list[str], round_name: str, scheduled_date: str, user: dict) -> dict:
    jid = job_key(jid)
    round_name = round_key(round_name)
    job = _get(db.jobs, jid, "Job")
    settings = db.interview_drives.find_one({"_id": jid}) or {}
    rounds = _rounds(settings)
    if settings.get("status", "Active") != "Active":
        raise TrackerError(409, "Reopen this drive before scheduling interviews.")
    known = _students_by_id(db, student_ids)
    missing = [sid for sid in student_ids if sid not in known]
    if missing:
        raise TrackerError(404, f"Unknown Student IDs: {', '.join(missing)}.")
    aliases = _student_aliases(known.values())
    sids = list(dict.fromkeys(known[sid]["_id"] for sid in student_ids))
    candidates = _job_candidate_ids(db, jid, aliases)
    collection = db.interview_applications
    existing = _applications_by_student(db, jid, aliases)
    requested = []
    for sid in sids:
        if sid not in candidates and sid not in existing:
            raise TrackerError(409, f"{sid} is not a candidate for this Job ID.")
        try:
            requested.append((sid, _schedule_check(existing.get(sid), round_name, scheduled_date, rounds)))
        except TrackerError as exc:
            raise TrackerError(exc.status, f"{sid}: {exc}") from exc

    items = []
    for sid, should_schedule in requested:
        doc = existing.get(sid)
        if not should_schedule:
            items.append({"student_id": sid, "status": "Already scheduled"})
            continue
        attempt = {
            "id": uuid4().hex, "scheduled_date": scheduled_date, "round": round_name,
            **dict.fromkeys(ATTEMPT_FIELDS), "attendance": "Scheduled",
            "audit": [{**_actor(user), "changes": {"attendance": {"from": None, "to": "Scheduled"}}}],
        }
        try:
            if doc is None:
                collection.insert_one({
                    "_id": uuid4().hex, "job_id": jid, "student_id": sid, "attempts": [attempt],
                    "job_details": {"company": job.get("company"), "role": job.get("role")},
                    "revision": 1, "final_outcome": "Pending", "decision": None,
                })
            else:
                doc["attempts"].append(attempt)
                _replace(db, doc)
            items.append({"student_id": sid, "status": "Scheduled"})
        except (DuplicateKeyError, TrackerError):
            current = collection.find_one({"_id": doc["_id"]} if doc else {"job_id": jid, "student_id": sid})
            try:
                committed = current is not None and not _schedule_check(current, round_name, scheduled_date, rounds)
            except TrackerError:
                committed = False
            items.append({"student_id": sid, "status": "Already scheduled" if committed else "Conflict"})
    return {"items": items}


def _find_attempt(doc: dict, attempt_id: str) -> dict:
    for attempt in doc["attempts"]:
        if attempt["id"] == attempt_id:
            return attempt
    raise TrackerError(404, "Interview attempt not found.")


def _application(db, application_id: str, revision: int | None = None) -> dict:
    doc = _get(db.interview_applications, application_id, "Application")
    if revision is not None and revision != doc["revision"]:
        raise TrackerError(409, "This application changed. Reload it and try again.")
    return doc


def _delete_application(db, doc: dict) -> None:
    if not db.interview_applications.delete_one({"_id": doc["_id"], "revision": doc["revision"]}).deleted_count:
        raise TrackerError(409, "This application changed. Reload it and try again.")


def delete_application(db, application_id: str, revision: int) -> dict:
    doc = _application(db, application_id, revision)
    _delete_application(db, doc)
    return {"application_id": application_id, "attempts_deleted": len(doc["attempts"])}


def delete_attempt(db, application_id: str, attempt_id: str, revision: int) -> dict:
    doc = _application(db, application_id, revision)
    doc["attempts"].remove(_find_attempt(doc, attempt_id))
    application_removed = not doc["attempts"] and doc["decision"] is None
    if application_removed:
        _delete_application(db, doc)
    else:
        if doc["decision"] is None:
            current = _current_attempt(doc, _drive_rounds(db, doc["job_id"]))
            doc["final_outcome"] = "Not hired" if current["result"] == "Rejected" else "Pending"
        _replace(db, doc)
    return {"attempt_id": attempt_id, "application_removed": application_removed}


def _view_attempt(attempt: dict, application_id: str, today: str, is_current: bool) -> dict:
    label = round_key(attempt["round"])
    next_round = round_key(attempt["next_round"]) if attempt["next_round"] else None
    return {
        **{k: v for k, v in attempt.items() if k != "audit"}, "application_id": application_id,
        "round": label, "round_label": ROUND_OPTIONS.get(label, label),
        "next_round": next_round, "next_round_label": ROUND_OPTIONS.get(next_round, next_round),
        "display_attendance": _attendance(attempt, today), "is_current": is_current,
    }


def get_attempt(db, application_id: str, attempt_id: str) -> dict:
    doc = _application(db, application_id)
    attempt = _find_attempt(doc, attempt_id)
    rounds = _drive_rounds(db, doc["job_id"])
    audit = [{**event, "at": as_utc(event["at"])} for event in attempt["audit"]]
    return {
        **_view_attempt(attempt, doc["_id"], today_ist().isoformat(), attempt is _current_attempt(doc, rounds)),
        "audit": audit, "revision": doc["revision"],
        "next_round_options": _next_round_options(doc, attempt, rounds),
    }


def _apply_rejection(doc: dict, attempt: dict, rounds: Sequence[str], user: dict) -> dict:
    by_round = _round_attempts(doc)
    round_name = round_key(attempt["round"])
    if by_round[round_name] is not attempt:
        return {}

    order = list(dict.fromkeys([*rounds, *by_round]))
    later = set(order[order.index(round_name) + 1:])
    cleared = [item for item in doc["attempts"] if round_key(item["round"]) in later]
    changes = {}
    if cleared:
        doc["attempts"] = [item for item in doc["attempts"] if round_key(item["round"]) not in later]
        doc.setdefault("cleared_attempts", []).append({
            **_actor(user), "rejected_attempt_id": attempt["id"], "attempts": cleared,
        })
        labels = [ROUND_OPTIONS.get(label, label) for label in order if label in later and label in by_round]
        changes["later_rounds"] = {"from": ", ".join(labels), "to": "Cleared"}

    previous = doc["final_outcome"]
    if previous != "Not hired":
        if doc["decision"] or previous == "Hired":
            _record_outcome(doc, "Not hired", None, user, explicit=False)
        else:
            doc["final_outcome"] = "Not hired"
        changes["final_outcome"] = {"from": previous, "to": "Not hired"}
    return changes


def _edit_attempt(doc: dict, attempt: dict, values: dict, user: dict, today: str, rounds: Sequence[str]) -> bool:
    values = {field: values[field] for field in ATTEMPT_FIELDS}
    is_current = attempt is _current_attempt(doc, rounds)
    attendance = values["attendance"]
    if attendance == "Attended":
        values["result"] = values["result"] or "Result pending"
    elif values["result"]:
        raise TrackerError(422, "Only attended interviews can have a result.")
    if (values["result"] == "Selected for next round") != bool(values["next_round"]):
        raise TrackerError(422, "Enter the next round only when selecting a student for it.")
    if values["rejection_reason"] and values["result"] != "Rejected":
        raise TrackerError(422, "Enter a rejection reason only for a rejected result.")
    values["feedback"] = values["feedback"] or None
    values["rejection_reason"] = values["rejection_reason"] or None
    if attendance in ("Attended", "No-show") and attempt["scheduled_date"] > today:
        raise TrackerError(422, "Attendance can be recorded on or after the scheduled date.")
    if not is_current and attendance == "Scheduled" and attempt["attendance"] != "Scheduled":
        raise TrackerError(422, "A previous attempt cannot be set back to Scheduled.")
    if values["next_round"]:
        next_round = round_key(values["next_round"])
        already_recorded = attempt["next_round"] and next_round == round_key(attempt["next_round"])
        if not already_recorded and next_round not in _next_round_options(doc, attempt, rounds):
            label = ROUND_OPTIONS.get(next_round, next_round)
            raise TrackerError(422, f"{label} is not available as the next round for this interview.")
        values["next_round"] = next_round
    changes = {k: {"from": attempt[k], "to": v} for k, v in values.items() if v != attempt[k]}
    attempt.update(values)
    if attempt["result"] == "Rejected":
        changes.update(_apply_rejection(doc, attempt, rounds, user))
    elif changes and is_current and doc["decision"] is None and doc["final_outcome"] != "Pending":
        changes["final_outcome"] = {"from": doc["final_outcome"], "to": "Pending"}
        doc["final_outcome"] = "Pending"
    if not changes:
        return False
    attempt["audit"].append({**_actor(user), "changes": changes})
    return True


def update_attempt(db, application_id: str, attempt_id: str, revision: int, values: dict, user: dict) -> dict:
    with write_lock(db):
        doc = _application(db, application_id, revision)
        attempt = _find_attempt(doc, attempt_id)
        rounds = _drive_rounds(db, doc["job_id"])
        if _edit_attempt(doc, attempt, values, user, today_ist().isoformat(), rounds):
            _replace(db, doc)
    return get_attempt(db, application_id, attempt_id)


def _round_status_edit(doc: dict, attempt: dict, status: str, rounds: Sequence[str]) -> dict:
    next_round = None
    if status in ("Selected", "Rejected", "Result pending", "On hold"):
        attendance, result = "Attended", status
        if status == "Selected":
            options = _next_round_options(doc, attempt, rounds)
            next_round = options[0] if options else None
            if next_round:
                result = "Selected for next round"
    else:
        attendance, result = status, None
    return {
        "attendance": attendance, "result": result, "next_round": next_round,
        "feedback": attempt["feedback"], "rejection_reason": attempt["rejection_reason"] if result == "Rejected" else None,
    }


def _record_outcome(doc: dict, outcome: str, note: str | None, user: dict, *, explicit: bool = True) -> None:
    history = doc.setdefault("outcome_history", [])
    if not history and doc["decision"]:
        history.append({"from": "Pending", **doc["decision"]})
    decision = {**_actor(user), "outcome": outcome, "note": note}
    history.append({**decision, "from": doc["final_outcome"]})
    doc["final_outcome"] = outcome
    doc["decision"] = decision if explicit and outcome != "Pending" else None


def update_application_grid(db, jid: str, rows: list[dict], user: dict) -> dict:
    with write_lock(db):
        return _update_application_grid(db, job_key(jid), rows, user)


def _update_application_grid(db, jid: str, rows: list[dict], user: dict) -> dict:
    ids = [row["application_id"] for row in rows]
    if len(set(ids)) != len(ids):
        raise TrackerError(422, "Submit each application once.")
    docs = {doc["_id"]: doc for doc in db.interview_applications.find({
        "_id": {"$in": ids}, "job_id": jid,
    })}
    rounds = _drive_rounds(db, jid)
    today = today_ist().isoformat()
    results = []
    for edit in rows:
        application_id = edit["application_id"]
        result = {"application_id": application_id}
        try:
            doc = docs.get(application_id)
            if doc is None:
                raise TrackerError(404, "Application not found for this job.")
            if edit["revision"] != doc["revision"]:
                raise TrackerError(409, "This application changed. Reload the row before editing it again.")
            by_round = _round_attempts(doc)
            ids = {attempt["id"] for attempt in by_round.values()}
            attempt_ids = [change["attempt_id"] for change in edit["rounds"]]
            if len(set(attempt_ids)) != len(attempt_ids):
                raise TrackerError(422, "Submit each round once.")
            changes_by_id = {change["attempt_id"]: change["status"] for change in edit["rounds"]}
            if changes_by_id.keys() - ids:
                raise TrackerError(422, "Only the latest scheduled attempt for each round can be edited here.")
            order = dict.fromkeys([*rounds, *by_round])
            changed = False
            for label in order:
                attempt = by_round.get(label)
                if attempt is None or attempt["id"] not in changes_by_id:
                    continue
                status = changes_by_id[attempt["id"]]
                values = _round_status_edit(doc, attempt, status, rounds)
                changed = _edit_attempt(doc, attempt, values, user, today, rounds) or changed
                if status == "Rejected":
                    break
            outcome = edit["final_outcome"]
            current = _current_attempt(doc, rounds)
            if outcome is not None and outcome != doc["final_outcome"]:
                if current and current["result"] == "Rejected" and outcome in ("Hired", "Pending"):
                    raise TrackerError(422, "Update the latest rejected round before changing the final status.")
                if outcome == "Pending" and current is None:
                    raise TrackerError(422, "A pending application needs a scheduled interview.")
                _record_outcome(doc, outcome, None, user)
                changed = True
            if changed:
                _replace(db, doc)
            result["status"] = 200
        except TrackerError as exc:
            result.update(status=exc.status, error=str(exc))
        results.append(result)
    return {"items": results}


def set_outcome(db, application_id: str, revision: int, outcome: str, note: str | None, user: dict) -> dict:
    doc = _application(db, application_id, revision)
    if doc["final_outcome"] != "Pending":
        raise TrackerError(409, "The application already has a final outcome.")
    _record_outcome(doc, outcome, note, user)
    _replace(db, doc)
    return {"application_id": application_id, "final_outcome": outcome}


def _related(db, docs: list[dict]) -> tuple[dict, dict]:
    students = _students_by_id(db, list({d["student_id"] for d in docs}))
    job_match = {"_id": {"$in": list({d["job_id"] for d in docs})}}
    jobs = {j["_id"]: j for j in db.jobs.find(job_match, {"company": 1, "role": 1})}
    settings = {j["_id"]: j for j in db.interview_drives.find(job_match)}
    drives = {}
    for doc in docs:
        jid = doc["job_id"]
        if jid not in drives:
            drives[jid] = _drive_row(jid, jobs.get(jid), settings.get(jid, {}), doc.get("job_details"))
    return students, drives


def _application_rows(db, flt: dict, history: bool = False, *, include_rounds: bool = False) -> list[dict]:
    docs = list(db.interview_applications.find(flt, {"attempts.audit": 0, "cleared_attempts": 0}))
    students, drives = _related(db, docs)
    if include_rounds:
        docs = _primary_applications(docs, {sid: student["_id"] for sid, student in students.items()}).values()
    today = today_ist().isoformat()
    rows = []
    for doc in docs:
        student = students.get(doc["student_id"], {"_id": doc["student_id"]})
        drive = drives[doc["job_id"]]
        current = _current_attempt(doc, drive["rounds"])
        schedulable = _schedulable_rounds(doc, drive["rounds"])
        round_name, status = _current(doc, current, today, schedulable)
        decision = doc["decision"]
        row = {
            **_student_row(student), "id": doc["_id"], "job_id": doc["job_id"], "company": drive.get("company"),
            "role": drive.get("role"), "drive_status": drive["status"], "current_round": round_name,
            "current_round_label": ROUND_OPTIONS.get(round_name, round_name),
            "current_status": status, "final_outcome": doc["final_outcome"], "revision": doc["revision"],
            "schedulable_rounds": schedulable if drive["status"] == "Active" else [],
            "current_attempt": _view_attempt(current, doc["_id"], today, True) if current else None,
            "decision": {**decision, "at": as_utc(decision["at"])} if decision else None,
        }
        if history:
            row["attempts"] = [_view_attempt(a, doc["_id"], today, a is current) for a in reversed(doc["attempts"])]
            row["outcome_history"] = [
                {**event, "at": as_utc(event["at"])} for event in doc.get("outcome_history", [])
            ]
        if include_rounds:
            row["mobile"] = student.get("mobile")
            row["rounds"] = {
                label: _view_attempt(attempt, doc["_id"], today, attempt is current)
                for label, attempt in _round_attempts(doc).items()
            }
        rows.append(row)
    return sorted(rows, key=lambda r: ((r["company"] or r["job_id"]).casefold(), r["job_id"],
                                       r["name"].casefold(), r["student_id"]))


def student_profile(db, sid: str) -> dict:
    student = _students_by_id(db, [sid]).get(sid)
    if not student:
        raise TrackerError(404, "Student not found.")
    ids = [student["_id"], *student.get("merged_from", [])]
    return {
        **_student_row(student),
        "applications": _application_rows(db, {"student_id": {"$in": ids}}, history=True),
    }


def drive_profile(db, jid: str) -> dict:
    records = drives(db, jid)
    if not records:
        raise TrackerError(404, "Hiring drive not found.")
    drive = records[0]
    return {**drive, "applications": _application_rows(db, {"job_id": drive["job_id"]}, include_rounds=True)}


def active_funnel(db) -> dict:
    rows = _application_rows(db, {"final_outcome": "Pending"})
    return {
        "items": rows, "active_applications": len(rows),
        "unique_students": len({row["student_id"] for row in rows}),
        "statuses": dict(Counter(row["current_status"] for row in rows)),
    }


def _counts(items: list[dict]) -> dict:
    attendance = Counter(row["display_attendance"] for row in items)
    results = Counter(row["result"] for row in items)
    return {
        "attempts": len(items), "unique_students": len({row["student_id"] for row in items}),
        "attendance": {label: attendance[label] for label in ATTENDANCE},
        "results": {label: results[label] for label in RESULTS},
    }


def attempt_report(db, scheduled_date: str | None, jid: str | None, company: str | None,
                   role: str | None, round_name: str | None, product: str | None) -> dict:
    flt = {"job_id": job_key(jid)} if jid is not None else {}
    if scheduled_date:
        flt["attempts.scheduled_date"] = scheduled_date
    today = today_ist().isoformat()
    docs = list(db.interview_applications.find(flt, {"attempts.audit": 0, "cleared_attempts": 0}))
    students, drives = _related(db, docs)
    items = []
    groups: dict[tuple, list] = {}
    options: dict[str, set] = {field: set() for field in ("company", "role", "round", "product")}
    filters = {"company": company, "role": role, "round": round_key(round_name) if round_name else None,
               "product": product}
    for doc in docs:
        student = _student_row(students.get(doc["student_id"], {"_id": doc["student_id"]}))
        drive = drives[doc["job_id"]]
        current = _current_attempt(doc, drive["rounds"])
        for attempt in doc["attempts"]:
            if scheduled_date and attempt["scheduled_date"] != scheduled_date:
                continue
            values = {"company": drive.get("company"), "role": drive.get("role"), "round": round_key(attempt["round"]),
                      "product": student["product"]}
            for field, value in values.items():
                if value:
                    options[field].add(value)
            if any(filters[k] and filters[k].casefold() != (v or "").casefold() for k, v in values.items()):
                continue
            item = {
                **_view_attempt(attempt, doc["_id"], today, attempt is current),
                "job_id": drive["job_id"], "company": values["company"],
                "role": values["role"], **student,
            }
            groups.setdefault((drive["job_id"], item["round"]), []).append(item)
            items.append(item)
    order = {key: {label: index for index, label in enumerate(drive["rounds"])} for key, drive in drives.items()}

    def round_order(jid: str, label: str):
        return (order[jid].get(label, len(order[jid])), label)

    summaries = [
        {"job_id": jid, "round": round_name, "round_label": group[0]["round_label"],
         "company": group[0]["company"], **_counts(group)}
        for (jid, round_name), group in sorted(groups.items(), key=lambda pair: (pair[0][0], round_order(*pair[0])))
    ]
    items.sort(key=lambda r: (r["scheduled_date"], r["job_id"], round_order(r["job_id"], r["round"]),
                              r["name"].casefold(), r["id"]))
    return {"items": items, "totals": _counts(items), "groups": summaries,
            "options": {k: sorted(v, key=str.casefold) for k, v in options.items()}}
