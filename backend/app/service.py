"""Saving one analytics run (job stats + students + applications)."""
from __future__ import annotations

import secrets
from collections import Counter
from contextlib import contextmanager
from datetime import timedelta

from pymongo import ReplaceOne, UpdateOne
from pymongo.errors import DuplicateKeyError

from .config import settings
from .identity import Conflict, StudentResolver, group_records
from .normalize import (MANUAL_STAGE_LABELS, SHEET_STAGES, STAGES, as_utc, better_category,
                        better_label, furthest_stage, job_key, now_utc)
from .schemas import RunIn, StageStats


class SaveBusy(Exception):
    """Another save is running right now."""


class RunMismatch(Exception):
    """The run_id was already used for a different job."""


class IdentityClash(Exception):
    """A student key was written by someone else at the same moment."""


# --------------------------------------------------------------------------- #
# Save lock: one save at a time, so two saves never fight over the same student.
# --------------------------------------------------------------------------- #
LOCK_ID = "save"


def acquire_lock(db, now) -> str:
    token = secrets.token_hex(8)
    doc = {"_id": LOCK_ID, "token": token, "expires_at": now + timedelta(seconds=settings.lock_seconds)}
    try:
        db.locks.insert_one(doc)
        return token
    except DuplicateKeyError:
        current = db.locks.find_one({"_id": LOCK_ID})
        if current and as_utc(current["expires_at"]) < now:
            # A crashed save left the lock behind: take it over.
            db.locks.delete_one({"_id": LOCK_ID, "token": current["token"]})
            try:
                db.locks.insert_one(doc)
                return token
            except DuplicateKeyError:
                pass
        raise SaveBusy("Another save is in progress. Try again in a minute.")


def release_lock(db, token: str) -> None:
    db.locks.delete_one({"_id": LOCK_ID, "token": token})


@contextmanager
def write_lock(db):
    token = acquire_lock(db, now_utc())
    try:
        yield
    finally:
        release_lock(db, token)


# --------------------------------------------------------------------------- #
# Save
# --------------------------------------------------------------------------- #
def _duplicate_response(stats_doc: dict) -> dict:
    return {"status": "already_saved", "run_id": stats_doc["_id"], "job_id": stats_doc["job_id"],
            "is_latest": stats_doc.get("is_latest", False), **stats_doc.get("save_summary", {}),
            "warnings": ["This run was already saved earlier, so nothing was written again."]}


def save_run(db, run: RunIn, *, analysis_id: str | None = None, keep_missing_applications: bool = False) -> dict:
    now = now_utc()
    run_at = as_utc(run.run_at) or now
    jkey = job_key(run.job_id)

    existing = db.job_stats.find_one({"_id": run.run_id})
    if existing:
        if existing["job_key"] != jkey:
            raise RunMismatch(f"run_id {run.run_id} was already used for job {existing['job_id']}.")
        return _duplicate_response(existing)

    token = acquire_lock(db, now)
    try:
        if analysis_id is not None and not db.analyses.find_one({"_id": analysis_id}, {"_id": 1}):
            raise LookupError("Analysis not found.")
        existing = db.job_stats.find_one({"_id": run.run_id})  # saved while we waited?
        if existing:
            return _duplicate_response(existing)
        return _save_locked(db, run, jkey, run_at, now, keep_missing_applications, sheet_run=analysis_id is not None)
    finally:
        release_lock(db, token)


def _resolve_run(db, run: RunIn, run_at, now, *, sheet_run: bool):
    rows = [row for row in run.candidates if row.stage in SHEET_STAGES] if sheet_run else run.candidates
    people, payload_conflicts, skipped = group_records(rows)
    resolver = StudentResolver(db, run_at, now)
    resolver.load(people)
    person_ids = [resolver.resolve(p) for p in people]

    # A candidate may appear in multiple stages or resolve to the same student as another row.
    apps: dict[str, dict] = {}
    for p, sid in zip(people, person_ids):
        sid = resolver.final_id(sid)
        a = apps.get(sid)
        if a is None:
            apps[sid] = {"stages": dict(p.stages), "category": p.category, "product": p.product,
                         "bucket": p.bucket, "tr_cleared": p.tr_cleared}
        else:
            for s in STAGES:
                a["stages"][s] = better_label(a["stages"][s], p.stages[s])
            if better_category(a["category"], p.category) != a["category"]:
                a["category"], a["product"] = p.category, p.product
            a["bucket"] = a["bucket"] or p.bucket
            a["tr_cleared"] = a["tr_cleared"] or p.tr_cleared

    conflicts = {c.id: c for c in [*payload_conflicts, *resolver.conflicts]}
    return resolver, apps, conflicts, len(people), skipped


def _application_details(app: dict, stored: dict, *, sheet_run: bool) -> dict:
    stages = dict(app["stages"])
    if sheet_run:
        stages.update({stage: stored.get("stages", {}).get(stage) for stage in MANUAL_STAGE_LABELS})
    overrides = stored.get("manual_stages", {})
    stages.update(overrides)
    return {
        "stages": stages, "furthest_stage": furthest_stage(stages),
        "category_at_run": app["category"], "product_at_run": app["product"],
        "bucket_at_run": app["bucket"], "tr_cleared_at_run": app["tr_cleared"],
    }


def _manual_stage_stats(stages: dict, applications: list[dict]) -> dict:
    result = dict(stages)
    ta = stages.get("TA", {}).get("unique", 0)
    for stage in MANUAL_STAGE_LABELS:
        rows = [app for app in applications if app.get("stages", {}).get(stage) is not None]
        categories = Counter(app.get("category_at_run") or "External" for app in rows)
        priority = Counter(app["stages"][stage] for app in rows)
        buckets = {key: {"candidates": 0, "tr_cleared": 0} for key in ("A", "B", "C", "D", "other", "not_in_bucket")}
        academy_tr = 0
        for app in rows:
            if app.get("category_at_run") != "Academy":
                continue
            bucket = app.get("bucket_at_run")
            key = bucket if bucket in ("A", "B", "C", "D") else "other" if bucket else "not_in_bucket"
            cleared = int(bool(app.get("tr_cleared_at_run")))
            buckets[key]["candidates"] += 1
            buckets[key]["tr_cleared"] += cleared
            academy_tr += cleared
        result[stage] = StageStats(
            present=True, rows=len(rows), unique=len(rows), academy=categories["Academy"],
            intensive=categories["Intensive"], external=categories["External"],
            academy_in_bucket=sum(buckets[key]["candidates"] for key in ("A", "B", "C", "D")),
            tr_cleared=sum(bool(app.get("tr_cleared_at_run")) for app in rows), academy_tr_cleared=academy_tr,
            pct_of_ta=round(100 * len(rows) / ta, 1) if ta else 0.0, buckets=buckets, priority=dict(priority),
        ).model_dump()
    previous = ta
    for stage in STAGES[1:]:
        stats = result.get(stage, {})
        n = stats.get("unique", 0)
        result[stage] = {**stats, "pct_of_prev": round(100 * n / previous, 1) if previous else 0.0}
        if stats.get("present"):
            previous = n
    return result


def set_candidate_stage(db, jid: str, sid: str, stage: str, value: str | None) -> dict:
    if stage not in MANUAL_STAGE_LABELS or (value is not None and value not in MANUAL_STAGE_LABELS[stage]):
        raise ValueError("Choose a valid status for this stage.")
    jkey = job_key(jid)
    with write_lock(db):
        job = db.jobs.find_one({"_id": jkey})
        match = {"job_key": jkey, "student_id": sid}
        app = db.applications.find_one(match)
        if not job or not app:
            raise LookupError("Candidate not found for this job.")
        write_candidate_stage_batch(db, job, stage, [(app, value)])
    return {"student_id": sid, "stages": {**app.get("stages", {}), stage: value}}


def write_candidate_stage_batch(db, job: dict, stage: str, changes: list[tuple[dict, str | None]]) -> int:
    """Write the validated changes under the caller's save lock, then refresh the funnel once."""
    now = now_utc()
    operations = [
        UpdateOne({"_id": app["_id"]}, {"$set": {
            f"stages.{stage}": value, f"manual_stages.{stage}": value,
            "furthest_stage": furthest_stage({**app.get("stages", {}), stage: value}), "updated_at": now,
        }})
        for app, value in changes
    ]
    for start in range(0, len(operations), 1000):
        db.applications.bulk_write(operations[start:start + 1000], ordered=True)
    latest = db.job_stats.find_one({"_id": job["latest_run_id"]}) if job.get("latest_run_id") else None
    if latest:
        apps = list(db.applications.find({"job_key": job["_id"]}))
        stats = _manual_stage_stats(latest["stages"], apps)
        db.job_stats.update_one({"_id": latest["_id"]}, {"$set": {"stages": stats}})
    return len(operations)


def sync_changes(db, run: RunIn) -> dict:
    """Compare the fetched sheet with persisted profiles without writing either."""
    jkey = job_key(run.job_id)
    now = now_utc()
    resolver, apps, conflicts, _, _ = _resolve_run(db, run, as_utc(run.run_at) or now, now, sheet_run=True)
    stored = {}
    for app in db.applications.find({"job_key": jkey}):
        sid = resolver.final_id(app["student_id"])
        if sid not in stored or sid == app["student_id"]:
            stored[sid] = app
    added = apps.keys() - stored.keys()
    changed = resolver.changed_profiles()
    for sid in apps.keys() & stored.keys():
        details = _application_details(apps[sid], stored[sid], sheet_run=True)
        if any(stored[sid].get(field) != value for field, value in details.items()):
            changed.add(sid)
    recorded_conflicts = db.identity_conflicts.count_documents({
        "_id": {"$in": list(conflicts)}, "job_ids": run.job_id,
    })
    latest = db.job_stats.find_one({"job_key": jkey}, {"stages": 1}, sort=[("run_at", -1)])
    current = (latest or {}).get("stages", {})
    imported_stats = {s: run.stages[s].model_dump() for s in SHEET_STAGES}
    return {
        "profiles_added": len(added),
        "profiles_updated": len(changed - added),
        "students_merged": len(resolver.merged_in_db),
        "identity_conflicts": len(conflicts) - recorded_conflicts,
        "report_changed": any(
            any(current.get(stage, {}).get(key) != value for key, value in stats.items() if key != "pct_of_prev")
            for stage, stats in imported_stats.items()
        ),
    }


def _save_locked(db, run: RunIn, jkey: str, run_at, now, keep_missing_applications: bool, *, sheet_run: bool) -> dict:
    warnings: list[str] = []
    job = db.jobs.find_one({"_id": jkey})
    if keep_missing_applications and not job:
        raise LookupError("The job was removed before the sync could be saved.")
    latest = db.job_stats.find_one({"job_key": jkey}, sort=[("run_at", -1)])
    is_newest = latest is None or run_at >= as_utc(latest["run_at"])
    if not is_newest:
        if keep_missing_applications:
            raise RunMismatch("A newer run was saved while you were reviewing. Sync from the sheet again.")
        warnings.append("A newer run of this job is already saved. This run was kept in the history "
                        "only; the job's latest numbers and student list did not change.")
    if job and run.sheet_url and job.get("sheet_urls") and run.sheet_url not in job["sheet_urls"]:
        warnings.append("This Job ID was saved before from a different sheet link. "
                        "Check that the Job ID is correct.")

    resolver, apps, all_conflicts, people_count, skipped = _resolve_run(db, run, run_at, now, sheet_run=sheet_run)
    if skipped:
        warnings.append(f"{skipped} row(s) had no mobile, email or user id and were skipped.")
    try:
        counts = resolver.flush()
    except DuplicateKeyError as exc:
        raise IdentityClash(f"A student key was written by another process: {exc}") from exc

    added = removed = 0
    stage_stats = {s: run.stages[s].model_dump() for s in STAGES}
    if is_newest:
        stored = {app["student_id"]: app for app in db.applications.find({"job_key": jkey})}
        ops = [ReplaceOne({"_id": f"{jkey}:{sid}"}, {
            "_id": f"{jkey}:{sid}", "job_key": jkey, "job_id": run.job_id, "student_id": sid,
            **_application_details(a, stored.get(sid, {}), sheet_run=sheet_run),
            "manual_stages": stored.get(sid, {}).get("manual_stages", {}),
            **({"remarks": stored[sid]["remarks"]} if stored.get(sid, {}).get("remarks") else {}),
            "run_id": run.run_id, "run_at": run_at, "updated_at": now,
        }, upsert=True) for sid, a in apps.items()]
        for i in range(0, len(ops), 1000):
            added += db.applications.bulk_write(ops[i:i + 1000], ordered=False).upserted_count
        # Students who were in the old run of this job but not in this one.
        if not keep_missing_applications:
            field = "stages" if sheet_run else "manual_stages"
            removed = db.applications.delete_many({
                "job_key": jkey, "run_id": {"$ne": run.run_id}, "remarks": {"$in": [None, ""]},
                **{f"{field}.{stage}": None for stage in MANUAL_STAGE_LABELS},
            }).deleted_count
        if sheet_run or any(app.get("manual_stages") for app in stored.values()):
            stage_stats = _manual_stage_stats(stage_stats, list(db.applications.find({"job_key": jkey})))

    # 3. Conflicts (each one is stored once and counted every time it shows up again).
    _record_conflicts(db, all_conflicts.values(), run.job_id, now)

    summary = {
        "rows_received": len(run.candidates), "rows_skipped": skipped, "people_in_run": people_count,
        **counts, "applications": len(apps) if is_newest else 0,
        "applications_added": added, "applications_removed": removed, "identity_conflicts": len(all_conflicts),
    }

    # 4. Stats snapshot. Its _id is the run_id, so it is written last: if anything above
    #    failed, sending the same run again simply redoes the save.
    company = (run.company or (job or {}).get("company") or None)
    role = (run.role or (job or {}).get("role") or None)
    db.job_stats.insert_one({
        "_id": run.run_id, "job_key": jkey, "job_id": run.job_id, "company": company, "role": role,
        "sheet_url": run.sheet_url, "sheet_title": run.sheet_title, "tr_rule": run.tr_rule,
        "run_at": run_at, "saved_at": now, "is_latest": is_newest,
        "stages": stage_stats,
        "save_summary": summary,
    })
    if is_newest:
        db.job_stats.update_many({"job_key": jkey, "_id": {"$ne": run.run_id}, "is_latest": True},
                                 {"$set": {"is_latest": False}})

    # 5. Job document.
    job_set = {"job_id": run.job_id, "updated_at": now}
    if is_newest:
        job_set.update(latest_run_id=run.run_id, latest_run_at=run_at, sheet_title=run.sheet_title,
                       sheet_url=run.sheet_url)
    if run.company:
        job_set["company"] = run.company
    if run.role:
        job_set["role"] = run.role
    job_update = {"$set": job_set, "$setOnInsert": {"created_at": now}, "$inc": {"run_count": 1}}
    if run.sheet_url:
        job_update["$addToSet"] = {"sheet_urls": run.sheet_url}
    db.jobs.update_one({"_id": jkey}, job_update, upsert=True)

    return {"status": "saved", "run_id": run.run_id, "job_id": run.job_id, "is_latest": is_newest,
            **summary, "warnings": warnings}


def _record_conflicts(db, conflicts, job_id: str, now) -> None:
    ops = []
    for c in conflicts:
        mobiles = [m for m in c.mobiles if m]
        ops.append(UpdateOne({"_id": c.id}, {
            "$setOnInsert": {"key_type": c.key_type, "key": c.key, "mobiles": mobiles,
                             "first_seen": now, "resolved": False},
            "$set": {"last_seen": now},
            "$addToSet": {"job_ids": job_id},
            "$inc": {"seen_count": 1},
        }, upsert=True))
    if ops:
        db.identity_conflicts.bulk_write(ops, ordered=False)


__all__ = ["save_run", "SaveBusy", "RunMismatch", "IdentityClash", "Conflict"]
