"""Validate and apply a bulk status update for one manual hiring stage."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from contextlib import nullcontext

from .normalize import MANUAL_STAGE_LABELS, job_key, pasted_mobile
from .service import RunMismatch, write_candidate_stage_batch, write_lock

_PHONE_HEADERS = {"mobile", "mobilenumber", "phone", "phonenumber", "contactnumber"}
_STATUS_HEADERS = {"status", "priority", "result", "rs", "sc", "as"}
_MAX_ROWS = 5000


def _rows(text: str):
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
        status_column = next((i for i, key in enumerate(header) if key in _STATUS_HEADERS), len(header))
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


def _match(db, job: dict, stage: str, rows: list, default_status: str | None):
    targets = []
    for line, identity, kind, raw_status in rows:
        mobile = pasted_mobile(identity) if kind != "student_id" else None
        field = kind or ("mobile" if mobile else "student_id")
        targets.append((line, field, mobile if field == "mobile" else identity, identity, raw_status))
    mobiles = {value for _, field, value, _, _ in targets if field == "mobile" and value}
    ids = {value for _, field, value, _, _ in targets if field == "student_id" and value}
    students = list(db.students.find({
        "$or": [{"mobile": {"$in": list(mobiles)}}, {"_id": {"$in": list(ids)}}, {"merged_from": {"$in": list(ids)}}],
    }, {"name": 1, "mobile": 1, "merged_from": 1}))
    by_mobile = {student["mobile"]: student for student in students if student.get("mobile")}
    by_id = {identity: student for student in students for identity in [student["_id"], *student.get("merged_from", [])]}
    apps = {app["student_id"]: app for app in db.applications.find({
        "job_key": job["_id"], "student_id": {"$in": [student["_id"] for student in students]},
        "stages.TA": {"$exists": True, "$nin": [None, ""]},
    })}

    items = []
    changes = []
    seen = {}
    errors = 0
    for line, field, value, identity, raw_status in targets:
        student = (by_mobile if field == "mobile" else by_id).get(value)
        app = apps.get(student["_id"]) if student else None
        previous = app.get("stages", {}).get(stage) if app else None
        item = {"line": line, "identity": identity, "name": None, "previous": previous, "value": None}
        item["outcome"] = "error"
        if field == "mobile" and not value:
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
                    overrides = app.get("manual_stages", {})
                    if stage in overrides and previous == status:
                        item.update(outcome="skipped", message="Already set")
                    else:
                        item.update(outcome="ready", message="Ready")
                        changes.append((app, status))
        errors += item["outcome"] == "error"
        items.append(item)
    return items, changes, errors


def stage_upload(db, jid: str, stage: str, text: str, default_status: str | None, preview_token: str | None) -> dict:
    if stage not in MANUAL_STAGE_LABELS:
        raise ValueError("Choose RS, SC, or AS.")
    if default_status:
        _status(stage, default_status)
    rows = _rows(text)
    with write_lock(db) if preview_token else nullcontext():
        job = db.jobs.find_one({"_id": job_key(jid)})
        if not job:
            raise LookupError("Job not found.")
        items, changes, errors = _match(db, job, stage, rows, default_status)
        digest = [
            (app["_id"], app.get("stages", {}).get(stage), stage in app.get("manual_stages", {}), value)
            for app, value in changes
        ]
        token = hashlib.sha256(json.dumps([job["_id"], stage, digest], sort_keys=True).encode()).hexdigest()
        if not preview_token:
            return {"items": items, "errors": errors, "ready": len(changes), "preview_token": token}
        if errors or (changes and token != preview_token):
            raise RunMismatch("The upload changed or has errors. Check candidates again before applying.")
        return {"updated": write_candidate_stage_batch(db, job, stage, changes)}
