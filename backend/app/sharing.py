"""Job-specific sharing batches and the screening evidence behind a share."""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta, timezone
from uuid import uuid4

from .normalize import furthest_stage, now_utc

IST = timezone(timedelta(hours=5, minutes=30))


def batches_for(db, job_key: str) -> list[dict]:
    return list(db.sharing_batches.find({"job_key": job_key}).sort("number", 1))


def _next_batch_number(batches: list[dict]) -> int:
    return batches[-1]["number"] + 1 if batches else 1


def ta_generation(job: dict) -> int:
    return job.get("ta_generation", job.get("run_count", 0))


def _canonical_ids(db, ids: set[str]) -> dict[str, str]:
    result = {sid: sid for sid in ids}
    pending = ids
    aliases = {}
    while pending:
        found = {row["_id"]: row["merged_into"] for row in db.student_merges.find(
            {"_id": {"$in": list(pending)}}, {"merged_into": 1},
        )}
        aliases.update(found)
        pending = set(found.values()) - set(aliases) - pending
    for sid in ids:
        seen = {sid}
        current = sid
        while current in aliases and aliases[current] not in seen:
            current = aliases[current]
            seen.add(current)
        result[sid] = current
    return result


def _current_members(members: list[dict], canonical: dict[str, str]) -> list[dict]:
    current = {}
    origins = {"existing": 0, "new": 1, "unknown": 2}
    for member in members:
        sid = canonical[member["student_id"]]
        prior = current.get(sid)
        if prior is None:
            current[sid] = {**member, "student_id": sid, "screening": dict(member["screening"]),
                            "history": list(member["history"])}
            continue
        if origins[member["ta_origin"]] < origins[prior["ta_origin"]]:
            prior["ta_origin"] = member["ta_origin"]
        prior["shared"] = prior.get("shared") or member.get("shared")
        prior["history"].extend(member["history"])
        for stage, result in member["screening"].items():
            previous = prior["screening"].get(stage)
            timestamp = result.get("reused_at") or result.get("at")
            previous_time = (previous.get("reused_at") or previous.get("at")) if previous else None
            if not previous or (timestamp and (not previous_time or timestamp > previous_time)):
                prior["screening"][stage] = result
        prior["history"].sort(key=lambda event: (event.get("reused_at") or event.get("at")).isoformat())
    return list(current.values())


def confirmed_profiles(db, job_key: str) -> dict[str, dict]:
    shares = [
        (batch, member) for batch in batches_for(db, job_key) if batch["status"] == "confirmed"
        for member in batch["members"] if member.get("shared")
    ]
    canonical = _canonical_ids(db, {member["student_id"] for _, member in shares})
    confirmed = {}
    for batch, member in shares:
        confirmed.setdefault(canonical[member["student_id"]], {
            "number": batch["number"], "priority": member["shared"],
        })
    return confirmed


def _member(app: dict, cutoff: int | None) -> dict:
    stages = app.get("stages", {})
    generation = app.get("ta_generation", 0)
    origin = "unknown" if not stages.get("TA") else "new" if cutoff is not None and generation > cutoff else "existing"
    return {"student_id": app["student_id"], "ta_origin": origin, "screening": {}, "history": [], "shared": None}


def _legacy_batch(job: dict, apps: list[dict], now) -> dict | None:
    members = []
    for app in apps:
        stages = app.get("stages", {})
        if stages.get("SP"):
            member = _member(app, None)
            member["shared"] = stages["SP"]
            member["screening"] = {
                stage: {"outcome": stages[stage], "by": None, "at": None}
                for stage in ("RS", "SC", "AS") if stages.get(stage) is not None
            }
            members.append(member)
    if not members:
        return None
    key = job["_id"]
    return {"_id": f"{key}:1", "job_key": key, "number": 1, "status": "confirmed",
            "ta_cutoff": ta_generation(job), "shared_on": None, "confirmed_at": now,
            "created_at": now, "created_by": None, "confirmed_by": None, "baseline": True, "members": members}


def seed_baseline(db, job: dict, apps: list[dict], now) -> None:
    if not db.sharing_batches.find_one({"job_key": job["_id"]}, {"_id": 1}):
        batch = _legacy_batch(job, apps, now)
        if batch:
            db.sharing_batches.insert_one(batch)


def initialize(db, job: dict) -> None:
    if not job.get("sharing_initialized"):
        key = job["_id"]
        seed_baseline(db, job, list(db.applications.find({"job_key": key})), now_utc())
        db.jobs.update_one({"_id": key}, {"$set": {"sharing_initialized": True}})


def create_draft(db, job: dict, user: dict, *, force_new: bool = False, upload_key: str | None = None) -> dict:
    key = job["_id"]
    initialize(db, job)
    batches = batches_for(db, key)
    if upload_key:
        existing = next((batch for batch in batches if batch.get("upload_key") == upload_key), None)
        if existing:
            return existing
    if not force_new:
        existing = next((batch for batch in reversed(batches) if batch["status"] == "draft"), None)
        if existing:
            return existing
    previous = next((batch for batch in reversed(batches) if batch["status"] == "confirmed"), None)
    number = _next_batch_number(batches)
    batch = {"_id": uuid4().hex, "job_key": key, "number": number, "status": "draft",
             "ta_cutoff": previous.get("confirmed_ta_generation", previous["ta_cutoff"]) if previous else None,
             "created_at": now_utc(), "created_by": user["_id"], "members": []}
    if upload_key:
        batch["upload_key"] = upload_key
    db.sharing_batches.insert_one(batch)
    return batch


def get_batch(db, job: dict, number: int, *, draft: bool = False, batch_id: str | None = None) -> dict:
    batch = db.sharing_batches.find_one({"job_key": job["_id"], "number": number})
    if not batch and number == 1 and not job.get("sharing_initialized"):
        batch = _legacy_batch(job, list(db.applications.find({"job_key": job["_id"], "stages.SP": {"$ne": None}})),
                              job.get("updated_at") or now_utc())
    if not batch or (batch_id is not None and batch["_id"] != batch_id):
        raise LookupError("Sharing batch not found.")
    if draft and batch["status"] != "draft":
        raise ValueError("This batch is already confirmed.")
    canonical = _canonical_ids(db, {member["student_id"] for member in batch["members"]})
    batch["members"] = _current_members(batch["members"], canonical)
    return batch


def delete_draft(db, job: dict, number: int, batch_id: str | None = None) -> None:
    batch = get_batch(db, job, number, draft=True, batch_id=batch_id)
    key = job["_id"]
    db.applications.update_many({"job_key": key, "proposed_sharing_batch": number},
                                {"$unset": {"proposed_sharing_batch": ""}})
    db.sharing_batches.delete_one({"_id": batch["_id"], "status": "draft"})


def add_members(db, batch: dict, apps: list[dict]) -> int:
    current = {member["student_id"] for member in batch["members"]}
    new = [_member(app, batch["ta_cutoff"]) for app in apps if app["student_id"] not in current]
    if new:
        db.sharing_batches.update_one({"_id": batch["_id"]}, {"$push": {"members": {"$each": new}}})
        batch["members"].extend(new)
    return len(new)


def record_screening(db, batch: dict, stage: str, updates: list[tuple[dict, str | None]], user: dict) -> int:
    additions = add_members(db, batch, [app for app, _ in updates])
    by_id = {member["student_id"]: member for member in batch["members"]}
    now = now_utc()
    changed = 0
    for app, outcome in updates:
        member = by_id[app["student_id"]]
        if stage in member["screening"] and member["screening"][stage]["outcome"] == outcome:
            continue
        result = {"outcome": outcome, "at": now, "by": user["_id"]}
        member["screening"][stage] = result
        member["history"].append({"stage": stage, **result})
        changed += 1
    if changed or additions:
        db.sharing_batches.update_one({"_id": batch["_id"]}, {"$set": {"members": batch["members"]}})
    return changed


def reuse_screening(db, job: dict, batch: dict, sid: str, user: dict) -> int:
    member = next((row for row in batch["members"] if row["student_id"] == sid), None)
    if not member:
        raise LookupError("Candidate not found in this batch.")
    changed = 0
    for previous in reversed(batches_for(db, job["_id"])):
        if previous["number"] >= batch["number"]:
            continue
        canonical = _canonical_ids(db, {row["student_id"] for row in previous["members"]})
        prior = next((row for row in _current_members(previous["members"], canonical) if row["student_id"] == sid), None)
        for stage, result in (prior or {}).get("screening", {}).items():
            if stage in member["screening"] or result["outcome"] is None:
                continue
            reused = {**result, "from_batch": result.get("from_batch", previous["number"]),
                      "reused_at": now_utc(), "reused_by": user["_id"]}
            member["screening"][stage] = reused
            member["history"].append({"stage": stage, **reused})
            changed += 1
    if changed:
        db.sharing_batches.update_one({"_id": batch["_id"]}, {"$set": {"members": batch["members"]}})
    return changed


def latest_sp_run_id(job: dict) -> str | None:
    return job.get("latest_sp_run_id", job.get("latest_run_id"))


def pending_priority(app: dict, job: dict) -> str | None:
    return app.get("manual_sp") or (app.get("sheet_sp") if app.get("sheet_sp_run_id") == latest_sp_run_id(job) else None)


def pending_apps(db, job: dict, batch_number: int | None = None) -> list[dict]:
    confirmed = confirmed_profiles(db, job["_id"])
    return [
        app for app in db.applications.find({"job_key": job["_id"], "stages.TA": {"$ne": None}, "$or": [
            {"manual_sp": {"$ne": None}}, {"sheet_sp_run_id": latest_sp_run_id(job), "sheet_sp": {"$ne": None}},
        ]})
        if app["student_id"] not in confirmed
        and (batch_number is None or app.get("proposed_sharing_batch") in (None, batch_number))
    ]


def add_sp_matches(db, job: dict, batch: dict) -> dict:
    pending = pending_apps(db, job, batch["number"])
    added = add_members(db, batch, pending)
    if pending:
        db.applications.update_many({"_id": {"$in": [app["_id"] for app in pending]}},
                                    {"$set": {"proposed_sharing_batch": batch["number"]}})
    return {"added": added, "matched": len(pending)}


def confirm(db, job: dict, batch: dict, student_ids: list[str], shared_on: date, remarks: str, user: dict) -> dict:
    ids = set(student_ids)
    existing = {member["student_id"] for member in batch["members"] if member.get("shared")}
    if ids and ids <= existing:
        return batch
    current = {member["student_id"] for member in batch["members"]}
    pending = {app["student_id"]: pending_priority(app, job) for app in pending_apps(db, job, batch["number"])}
    if not ids or not ids <= current or not ids <= pending.keys():
        raise ValueError("Select pending SP candidates from this batch who are in the job's TA list.")
    if shared_on > now_utc().astimezone(IST).date():
        raise ValueError("The sharing date cannot be in the future.")
    for member in batch["members"]:
        if member["student_id"] in ids:
            member["shared"] = pending[member["student_id"]]
            member["shared_on"] = shared_on.isoformat()
            member["shared_by"] = user["_id"]
    if batch["status"] == "draft":
        batch.update(status="confirmed", shared_on=shared_on.isoformat(), confirmed_at=now_utc(),
                     confirmed_by=user["_id"], confirmed_ta_generation=ta_generation(job), remarks=remarks.strip())
    db.sharing_batches.replace_one({"_id": batch["_id"]}, batch)
    db.applications.update_many({"job_key": job["_id"], "student_id": {"$in": list(ids)}},
                                {"$unset": {"proposed_sharing_batch": "", "manual_sp": ""}})
    return batch


def public_batch(batch: dict, students: dict | None = None) -> dict:
    students = students or {}
    members = [{**member, "name": students.get(member["student_id"], {}).get("name") or member["student_id"]}
               for member in batch["members"]]
    return {**{key: value for key, value in batch.items() if key not in ("_id", "upload_key")},
            "id": batch["_id"], "members": members,
            "considered": dict(Counter(member["ta_origin"] for member in members)),
            "shared": dict(Counter(member["ta_origin"] for member in members if member.get("shared")))}


def job_batches(db, job: dict) -> dict:
    batches = batches_for(db, job["_id"])
    pending = pending_apps(db, job)
    if not batches and not job.get("sharing_initialized"):
        baseline = _legacy_batch(job, list(db.applications.find({"job_key": job["_id"], "stages.SP": {"$ne": None}})),
                                 job.get("updated_at") or now_utc())
        if baseline:
            batches = [baseline]
    canonical = _canonical_ids(db, {member["student_id"] for batch in batches for member in batch["members"]})
    for batch in batches:
        batch["members"] = _current_members(batch["members"], canonical)
    ids = set(canonical.values())
    ids.update(app["student_id"] for app in pending)
    students = {row["_id"]: row for row in db.students.find({"_id": {"$in": list(ids)}}, {"name": 1})}
    shared = {member["student_id"] for batch in batches for member in batch["members"] if member.get("shared")}
    without_ta = db.applications.count_documents({
        "job_key": job["_id"], "sheet_sp_run_id": latest_sp_run_id(job),
        "sheet_sp": {"$ne": None}, "stages.TA": None,
    })
    return {"batches": [public_batch(batch, students) for batch in batches],
            "next_batch_number": _next_batch_number(batches),
            "pending_sp": [{"student_id": app["student_id"], "name": students.get(app["student_id"], {}).get("name")
                            or app["student_id"], "priority": pending_priority(app, job),
                            "batch_number": app.get("proposed_sharing_batch")} for app in pending],
            "shared_total": len(shared), "sp_without_ta": without_ta}


def projected_stages(app: dict, shared: dict | None) -> dict:
    stages = {**app.get("stages", {}), "SP": shared["priority"] if shared else None}
    return {"stages": stages, "furthest_stage": furthest_stage(stages),
            "sharing_batch": shared["number"] if shared else None}
