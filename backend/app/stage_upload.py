"""Validate and apply bulk uploads for TA and manual hiring stages."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import secrets
from contextlib import nullcontext

from pymongo import UpdateOne

from . import sharing
from .normalize import MANUAL_STAGE_LABELS, OTHER_LABEL, TA_LABEL, clean_text, job_key, now_utc, pasted_mobile
from .schemas import BatchDestination
from .service import RunMismatch, write_candidate_stage_batch, write_lock, write_ta_batch

_PHONE_HEADERS = {"mobile", "mobilenumber", "phone", "phonenumber", "contactnumber"}
_STATUS_HEADERS = {"status", "priority", "result", "rs", "sc", "as", "sp"}
_NAME_HEADERS = {"name", "fullname", "candidatename", "studentname"}
_MAX_ROWS = 5000


def _rows(text: str, value_headers: set[str] = _STATUS_HEADERS):
    source = text.lstrip("\ufeff")
    first = next((line for line in source.splitlines() if line.strip()), "")
    reader = csv.reader(io.StringIO(source), delimiter="\t" if "\t" in first else ",", strict=True)
    try:
        rows = [(reader.line_num, [value.strip() for value in row]) for row in reader if any(v.strip() for v in row)]
    except csv.Error as exc:
        raise ValueError(f"Invalid CSV near line {reader.line_num}.") from exc
    if not rows:
        raise ValueError("Upload a CSV or paste candidate numbers.")

    header = [re.sub(r"[^a-z0-9]", "", value.lower()) for value in rows[0][1]]
    identifier_column = next((i for i, key in enumerate(header) if key in _PHONE_HEADERS | {"studentid"}), None)
    identity_type = None
    status_column = 1
    if identifier_column is not None:
        identity_type = "student_id" if header[identifier_column] == "studentid" else "mobile"
        status_column = next((i for i, key in enumerate(header) if key in value_headers), len(header))
        rows = rows[1:]
    else:
        identifier_column = 0
    if not 1 <= len(rows) <= _MAX_ROWS:
        raise ValueError(f"Enter between 1 and {_MAX_ROWS:,} candidate rows.")

    return [
        (line, row[identifier_column] if identifier_column < len(row) else "", identity_type,
         row[status_column] if status_column < len(row) else "")
        for line, row in rows
    ]


def _status(stage: str, value: str) -> str | None:
    key = re.sub(r"[\s/_-]", "", value).casefold()
    if key == "clear":
        return None
    key = {"selected": "select", "rejected": "reject", "onhold": "hold"}.get(key, key)
    for status in MANUAL_STAGE_LABELS[stage]:
        if status.casefold() == key:
            return status
    raise ValueError("Enter a valid status or choose a default status.")


def _job_targets(db, job: dict, rows: list, *, require_ta: bool = True):
    targets = []
    for line, identity, kind, raw_status in rows:
        mobile = pasted_mobile(identity) if kind != "student_id" else None
        field = kind or ("mobile" if mobile else "student_id")
        targets.append((line, field, mobile if field == "mobile" else identity, identity, raw_status))
    mobiles = {value for _, field, value, _, _ in targets if field == "mobile" and value}
    ids = {value for _, field, value, _, _ in targets if field == "student_id" and value}
    students = list(db.students.find({
        "$or": [{"mobile": {"$in": list(mobiles)}}, {"_id": {"$in": list(ids)}}, {"merged_from": {"$in": list(ids)}}],
    }, {"name": 1, "mobile": 1, "merged_from": 1, "product": 1, "category": 1, "bucket": 1, "tr_cleared": 1}))
    by_mobile = {student["mobile"]: student for student in students if student.get("mobile")}
    by_id = {identity: student for student in students for identity in [student["_id"], *student.get("merged_from", [])]}
    apps = {app["student_id"]: app for app in db.applications.find({
        "job_key": job["_id"], "student_id": {"$in": [student["_id"] for student in students]},
        **({"stages.TA": {"$exists": True, "$nin": [None, ""]}} if require_ta else {}),
    })}
    for line, field, value, identity, raw_status in targets:
        student = (by_mobile if field == "mobile" else by_id).get(value)
        mobile = value if field == "mobile" else None
        yield line, identity, raw_status, student, apps.get(student["_id"]) if student else None, mobile, field == "mobile" and not value


def add_batch_candidates(db, job: dict, batch: dict, text: str) -> dict:
    matched = {}
    for _, _, _, _, app, _, _ in _job_targets(db, job, _rows(text)):
        if app:
            matched[app["student_id"]] = app
    return {"added": sharing.add_members(db, batch, list(matched.values())), "matched": len(matched)}


def _match(db, job: dict, stage: str, rows: list, default_status: str | None, batch: dict | None):
    member_results = {member["student_id"]: member["screening"] for member in batch["members"]} if batch else {}
    items = []
    changes = []
    seen = {}
    errors = 0
    for line, identity, raw_status, student, app, _, invalid_mobile in _job_targets(db, job, rows):
        recorded = member_results.get(app["student_id"], {}) if app else {}
        previous = recorded.get(stage, {}).get("outcome") if batch else app.get("stages", {}).get(stage) if app else None
        item = {"line": line, "identity": identity, "name": None, "previous": previous, "value": None}
        item["outcome"] = "error"
        if invalid_mobile:
            item["message"] = "Enter a valid mobile number."
        elif not app:
            item.update(outcome="skipped", message="Not in this job's TA list")
        else:
            item["name"] = student.get("name") or student["_id"]
            try:
                status = _status(stage, raw_status or default_status or "")
            except ValueError as exc:
                item["message"] = str(exc)
            else:
                item["value"] = status
                sid = student["_id"]
                if sid in seen:
                    if seen[sid] == status:
                        item.update(outcome="skipped", message="Duplicate row")
                    else:
                        item["message"] = "This candidate has conflicting statuses."
                else:
                    seen[sid] = status
                    overrides = recorded if batch else app.get("manual_stages", {})
                    if stage in overrides and previous == status:
                        item.update(outcome="skipped", message="Already set")
                    else:
                        item.update(outcome="ready", message="Ready")
                        changes.append((app, status))
        errors += item["outcome"] == "error"
        items.append(item)
    return items, changes, errors


def _match_ta(db, job: dict, rows: list, batch: dict | None):
    members = {member["student_id"] for member in batch["members"]} if batch else set()
    items, changes, seen = [], [], set()
    for line, identity, raw_name, student, app, mobile, invalid_mobile in _job_targets(db, job, rows, require_ta=False):
        name = (student.get("name") or student["_id"]) if student else clean_text(raw_name)
        key = student["_id"] if student else mobile
        previous = (app or {}).get("stages", {}).get("TA")
        item = {"line": line, "identity": identity, "name": name, "previous": previous, "value": TA_LABEL,
                "outcome": "error"}
        if invalid_mobile:
            item["message"] = "Enter a valid mobile number."
        elif not key:
            item["message"] = "Enter a valid mobile number or an existing Student ID."
        elif key in seen:
            item.update(outcome="skipped", message="Duplicate row")
        elif not name:
            item["message"] = "Enter a name for this new student."
        elif key in members and previous:
            item.update(outcome="skipped", message="Already in this batch")
        else:
            item.update(outcome="ready", message="Add to batch" if previous else "Add to TA and batch")
            changes.append((student, app, mobile, name))
        if item["outcome"] != "error":
            seen.add(key)
        items.append(item)
    return items, changes, sum(item["outcome"] == "error" for item in items)


def _sp_priority(value: str) -> str:
    priority = value.strip().upper()
    if priority in ("P1", "P2", "P3"):
        return priority
    raise ValueError("Enter P1, P2, or P3 as the SP priority, or leave it blank.")


def _match_sp(db, job: dict, rows: list, batch: dict, default_status: str | None):
    confirmed = sharing.confirmed_profiles(db, job["_id"])
    members = {member["student_id"] for member in batch["members"]}
    number = batch.get("number")
    items, changes, seen = [], [], {}
    for line, identity, raw_priority, student, app, _, invalid_mobile in _job_targets(db, job, rows):
        previous = sharing.pending_priority(app, job) if app else None
        item = {"line": line, "identity": identity, "name": None, "product": None, "previous": previous,
                "value": None, "outcome": "error"}
        if invalid_mobile:
            item["message"] = "Enter a valid mobile number."
        elif not app:
            item.update(outcome="skipped", message="Not in this job's TA list")
        else:
            sid = app["student_id"]
            item.update(name=student.get("name") or sid,
                        product=app.get("product_at_run") or app.get("category_at_run") or student.get("product"))
            assigned = app.get("proposed_sharing_batch")
            if sid in confirmed:
                item.update(outcome="skipped", message=f"Already shared in Batch {confirmed[sid]['number']}")
            elif previous and assigned is not None and assigned != number:
                item.update(outcome="skipped", message=f"Pending in Batch {assigned}")
            else:
                try:
                    priority = _sp_priority(raw_priority or default_status) if raw_priority or default_status else previous or OTHER_LABEL
                except ValueError as exc:
                    item["message"] = str(exc)
                else:
                    item["value"] = priority
                    if sid in seen and seen[sid] != priority:
                        item["message"] = "This candidate has conflicting SP priorities."
                    elif sid in seen:
                        item.update(outcome="skipped", message="Duplicate row")
                    elif sid in members and previous == priority and assigned == number:
                        item.update(outcome="skipped", message="Already pending in this batch")
                    else:
                        item.update(outcome="ready", message="Add to batch for confirmation")
                        changes.append((app, priority))
                    seen[sid] = priority
        items.append(item)
    return items, changes, sum(item["outcome"] == "error" for item in items)


def stage_upload(db, jid: str, stage: str, text: str, default_status: str | None, preview_token: str | None,
                 batch_number: int | None = None, user: dict | None = None, destination: BatchDestination | None = None,
                 upload_id: str | None = None) -> dict:
    ta_upload = stage == "TA"
    sp_upload = stage == "SP"
    if ta_upload:
        if destination is None:
            raise ValueError("Choose where to put this TA upload.")
        if default_status:
            raise ValueError("TA uploads use the Applied status.")
    elif sp_upload:
        if destination is None:
            raise ValueError("Choose where to put this SP upload.")
        if default_status:
            _sp_priority(default_status)
    elif default_status:
        _status(stage, default_status)
    rows = _rows(text, _NAME_HEADERS if ta_upload else _STATUS_HEADERS)
    with write_lock(db) if preview_token else nullcontext():
        job = db.jobs.find_one({"_id": job_key(jid)})
        if not job:
            raise LookupError("Job not found.")
        create = destination is not None and destination.mode == "new"
        if create and preview_token and not upload_id:
            raise ValueError("Check the upload before creating a batch.")
        if destination and destination.number is not None:
            batch_number = destination.number
        upload_id = (upload_id or secrets.token_hex(16)) if create else None
        upload_key = f"stage:{upload_id}" if upload_id else None
        if create:
            batch = db.sharing_batches.find_one({"job_key": job["_id"], "upload_key": upload_key}) or {"members": []}
        else:
            batch = (sharing.get_batch(db, job, batch_number, draft=destination is None,
                                       batch_id=destination.batch_id if destination else None)
                     if batch_number is not None else None)
        if ta_upload:
            items, changes, errors = _match_ta(db, job, rows, batch)
            digest = rows
        elif sp_upload:
            items, changes, errors = _match_sp(db, job, rows, batch, default_status)
            digest = [rows, default_status]
        else:
            items, changes, errors = _match(db, job, stage, rows, default_status, batch)
            digest = [(item["identity"], item["previous"], item["value"]) for item in items if item["outcome"] == "ready"]
        token_data = [job["_id"], stage, batch_number, upload_id, digest]
        if not create and batch is not None:
            token_data.append(batch["_id"])
        if not ta_upload and not sp_upload:
            token_data.append([app["_id"] for app, _ in changes])
        token = hashlib.sha256(json.dumps(token_data, sort_keys=True).encode()).hexdigest()
        if not preview_token:
            return {"items": items, "errors": errors, "ready": len(changes), "preview_token": token, "upload_id": upload_id}
        if errors or (changes and token != preview_token):
            raise RunMismatch("The upload changed or has errors. Check candidates again before applying.")
        if batch and changes:
            sharing.initialize(db, job)
            job["sharing_initialized"] = True
            if create and "number" not in batch:
                batch = sharing.create_draft(db, job, user, force_new=True, upload_key=upload_key)
        if ta_upload:
            updated = write_ta_batch(db, job, batch, changes, now_utc()) if changes else 0
            return {"updated": updated, **({"batch_number": batch["number"]} if "number" in batch else {})}
        if sp_upload:
            if changes:
                sharing.add_members(db, batch, [app for app, _ in changes])
                updates = [UpdateOne({"_id": app["_id"]}, {"$set": {
                    "manual_sp": priority, "proposed_sharing_batch": batch["number"],
                }}) for app, priority in changes]
                for start in range(0, len(updates), 1000):
                    db.applications.bulk_write(updates[start:start + 1000], ordered=True)
            return {"updated": len(changes), **({"batch_number": batch["number"]} if "number" in batch else {})}
        updated = write_candidate_stage_batch(db, job, stage, changes)
        if batch and user:
            sharing.record_screening(db, batch, stage, changes, user)
        return {"updated": updated, **({"batch_number": batch["number"]} if destination and batch and "number" in batch else {})}
