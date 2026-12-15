"""Saving one analytics run (job stats + students + applications)."""
from __future__ import annotations

import secrets
from collections import Counter
from contextlib import contextmanager
from datetime import timedelta

from pymongo import ReplaceOne, UpdateOne
from pymongo.errors import DuplicateKeyError

from . import sharing
from .config import settings
from .identity import Conflict, Person, StudentResolver, group_records
from .normalize import (MANUAL_STAGE_LABELS, SHEET_STAGES, STAGES, TA_LABEL, as_utc, better_category,
                        better_label, furthest_stage, job_key, now_utc)
from .schemas import BatchDestination, RunIn, StageStats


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


def save_run(db, run: RunIn, *, analysis_id: str | None = None, keep_missing_applications: bool = False,
             batch_destination: BatchDestination | None = None, user: dict | None = None,
             ta_only: bool = False) -> dict:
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
        return _save_locked(db, run, jkey, run_at, now, keep_missing_applications, sheet_run=analysis_id is not None,
                            destination=batch_destination, user=user, ta_only=ta_only)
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


def _application_stage_stats(stage: str, rows: list[dict], present: bool) -> dict:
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
    return StageStats(
        present=present, rows=len(rows), unique=len(rows), academy=categories["Academy"],
        intensive=categories["Intensive"], external=categories["External"],
        academy_in_bucket=sum(buckets[key]["candidates"] for key in ("A", "B", "C", "D")),
        tr_cleared=sum(bool(app.get("tr_cleared_at_run")) for app in rows), academy_tr_cleared=academy_tr,
        buckets=buckets, priority=dict(priority),
    ).model_dump()


def _manual_stage_stats(stages: dict, applications: list[dict], *, include_sp: bool = False,
                        run_id: str | None = None) -> dict:
    result = dict(stages)
    added_ta = [app for app in applications if app.get("manual_stages", {}).get("TA")
                and app.get("sheet_ta_run_id") != run_id]
    if added_ta:
        base = result.get("TA", {})
        manual = _application_stage_stats("TA", added_ta, True)
        totals = {key: base.get(key, 0) + manual[key] for key in (
            "rows", "unique", "academy", "intensive", "external", "academy_in_bucket", "tr_cleared", "academy_tr_cleared",
        )}
        buckets = {key: dict(counts) for key, counts in base.get("buckets", {}).items()}
        for key, counts in manual["buckets"].items():
            previous = buckets.get(key, {})
            buckets[key] = {field: count + previous.get(field, 0) for field, count in counts.items()}
        result["TA"] = {**base, **totals, "present": True, "pct_of_ta": 100.0, "pct_of_prev": 100.0,
                        "buckets": buckets, "priority": dict(Counter(base.get("priority", {})) + Counter(manual["priority"]))}
    ta = result.get("TA", {}).get("unique", 0)
    stages_to_count = (*MANUAL_STAGE_LABELS, "SP") if include_sp else MANUAL_STAGE_LABELS
    for stage in stages_to_count:
        rows = [app for app in applications if app.get("stages", {}).get(stage) is not None]
        stats = _application_stage_stats(stage, rows, stage != "SP" or bool(rows) or bool(stages.get("SP", {}).get("present")))
        result[stage] = {**stats, "pct_of_ta": round(100 * len(rows) / ta, 1) if ta else 0.0}
    previous = ta
    for stage in STAGES[1:]:
        stats = result.get(stage, {})
        n = stats.get("unique", 0)
        result[stage] = {**stats, "pct_of_prev": round(100 * n / previous, 1) if previous else 0.0}
        if stats.get("present"):
            previous = n
    return result


def refresh_stage_stats(db, job: dict, *, applications: list[dict] | None = None) -> None:
    latest = db.job_stats.find_one({"_id": job["latest_run_id"]}) if job.get("latest_run_id") else None
    if latest:
        if applications is None:
            applications = list(db.applications.find({"job_key": job["_id"]}))
        sheet_ta = latest.get("sheet_ta_stats", latest["stages"]["TA"])
        stages = {**latest["stages"], "TA": sheet_ta}
        stats = _manual_stage_stats(stages, applications, include_sp=bool(job.get("sharing_initialized")),
                                    run_id=latest["_id"])
        db.job_stats.update_one({"_id": latest["_id"]}, {"$set": {"stages": stats, "sheet_ta_stats": sheet_ta}})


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
    refresh_stage_stats(db, job)
    return len(operations)


def write_ta_batch(db, job: dict, batch: dict, changes: list, now) -> int:
    """Add candidates to TA under the caller's save lock, preserving existing profiles and stages."""
    resolver = StudentResolver(db, now, now)
    new_students = {}
    for student, _, mobile, name in changes:
        if student is None:
            sid = resolver.resolve(Person(mobile=mobile, name=name, category="External"))
            new_students[mobile] = resolver.docs[sid]
    resolver.flush()

    generation = sharing.ta_generation(job) + 1
    if any(not (app or {}).get("stages", {}).get("TA") for _, app, _, _ in changes):
        db.jobs.update_one({"_id": job["_id"]}, {"$set": {"ta_generation": generation}})
    operations, members = [], []
    for student, app, mobile, _ in changes:
        if app and app.get("stages", {}).get("TA"):
            members.append(app)
            continue
        profile = student if student is not None else new_students[mobile]
        sid = profile["_id"]
        stages = {**dict.fromkeys(STAGES), **(app or {}).get("stages", {}), "TA": TA_LABEL}
        fields = {
            "stages": stages, "furthest_stage": furthest_stage(stages), "manual_stages.TA": TA_LABEL,
            "ta_generation": (app or {}).get("ta_generation", generation),
            "ta_first_seen_at": (app or {}).get("ta_first_seen_at") or now, "updated_at": now,
        }
        if (app and sharing.pending_priority(app, job)
                and not app.get("proposed_sharing_batch") and not stages.get("SP")):
            fields["proposed_sharing_batch"] = batch["number"]
        operations.append(UpdateOne({"_id": f"{job['_id']}:{sid}"}, {"$set": fields, "$setOnInsert": {
            "job_key": job["_id"], "job_id": job["job_id"], "student_id": sid, "run_id": job.get("latest_run_id"),
            "run_at": now, "category_at_run": profile.get("category") or "External", "product_at_run": profile.get("product"),
            "bucket_at_run": profile.get("bucket"), "tr_cleared_at_run": bool(profile.get("tr_cleared")),
        }}, upsert=True))
        members.append({"student_id": sid, **fields})
    for start in range(0, len(operations), 1000):
        db.applications.bulk_write(operations[start:start + 1000], ordered=True)
    refresh_stage_stats(db, job)
    sharing.add_members(db, batch, members)
    return len(changes)


def refresh_shared_profiles(db, job: dict) -> None:
    confirmed = sharing.confirmed_profiles(db, job["_id"])
    apps = list(db.applications.find({"job_key": job["_id"]}))
    ops = []
    for app in apps:
        projection = sharing.projected_stages(app, confirmed.get(app["student_id"]))
        if any(app.get(key) != value for key, value in projection.items()):
            ops.append(UpdateOne({"_id": app["_id"]}, {"$set": projection}))
            app.update(projection)
    if ops:
        db.applications.bulk_write(ops, ordered=False)
    refresh_stage_stats(db, {**job, "sharing_initialized": True}, applications=apps)


def _sheet_batch_rows(apps: dict, stored: dict, latest_run_id: str | None, confirmed: set[str]) -> tuple[set[str], set[str]]:
    new_ta = set()
    new_sp = set()
    for sid, app in apps.items():
        stages = app["stages"]
        if not stages.get("TA"):
            continue
        previous = stored.get(sid, {})
        had_ta = bool(previous.get("stages", {}).get("TA"))
        if not had_ta and "ta_generation" not in previous:
            new_ta.add(sid)
        had_sp = had_ta and previous.get("sheet_sp") and previous.get("sheet_sp_run_id") == latest_run_id
        if stages.get("SP") and sid not in confirmed and not had_sp:
            new_sp.add(sid)
    return new_ta, new_sp


def sync_changes(db, run: RunIn, *, ta_only: bool = False) -> dict:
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
        previous = stored[sid]
        details["stages"].update(SP=previous.get("stages", {}).get("SP"))
        details["furthest_stage"] = furthest_stage(details["stages"])
        if any(previous.get(field) != value for field, value in details.items()):
            changed.add(sid)
    recorded_conflicts = db.identity_conflicts.count_documents({
        "_id": {"$in": list(conflicts)}, "job_ids": run.job_id,
    })
    latest = db.job_stats.find_one({"job_key": jkey}, {"stages": 1, "sheet_sp_stats": 1, "sheet_ta_stats": 1},
                                   sort=[("run_at", -1)]) or {}
    current = dict(latest.get("stages", {}))
    if "sheet_ta_stats" in latest:
        current["TA"] = latest["sheet_ta_stats"]
    if "sheet_sp_stats" in latest:
        current["SP"] = latest["sheet_sp_stats"]
    imported_stats = {s: run.stages[s].model_dump() for s in (("TA",) if ta_only else SHEET_STAGES)}
    old_sp = {sid: app.get("sheet_sp", app.get("stages", {}).get("SP")) for sid, app in stored.items()
              if "sheet_sp_run_id" not in app or app["sheet_sp_run_id"] == latest.get("_id")}
    old_sp = {sid: value for sid, value in old_sp.items() if value}
    incoming_sp = {sid: app["stages"]["SP"] for sid, app in apps.items() if app["stages"].get("SP")}
    confirmed = {resolver.final_id(sid) for sid in sharing.confirmed_profiles(db, jkey)}
    confirmed.update(sid for sid, app in stored.items() if app.get("stages", {}).get("SP"))
    new_ta, new_sp = _sheet_batch_rows(apps, stored, latest.get("_id"), confirmed)
    return {
        "profiles_added": len(added),
        "profiles_updated": len(changed - added),
        "students_merged": len(resolver.merged_in_db),
        "identity_conflicts": len(conflicts) - recorded_conflicts,
        "new_ta": len(new_ta),
        "new_sp": len(new_sp),
        "report_changed": (not ta_only and old_sp != incoming_sp) or any(
            any(current.get(stage, {}).get(key) != value for key, value in stats.items() if key != "pct_of_prev")
            for stage, stats in imported_stats.items()
        ),
    }


def _save_locked(db, run: RunIn, jkey: str, run_at, now, keep_missing_applications: bool, *, sheet_run: bool,
                 destination: BatchDestination | None, user: dict | None, ta_only: bool) -> dict:
    warnings: list[str] = []
    job = db.jobs.find_one({"_id": jkey})
    if keep_missing_applications and not job:
        raise LookupError("The job was removed before the sync could be saved.")
    latest = db.job_stats.find_one({"job_key": jkey}, sort=[("run_at", -1)])
    is_newest = latest is None or run_at >= as_utc(latest["run_at"])
    if not is_newest:
        if keep_missing_applications or destination:
            raise RunMismatch("A newer run was saved while you were reviewing. Sync from the sheet again.")
        warnings.append("A newer run of this job is already saved. This run was kept in the history "
                        "only; the job's latest numbers and student list did not change.")
    if job and run.sheet_url and job.get("sheet_urls") and run.sheet_url not in job["sheet_urls"]:
        warnings.append("This Job ID was saved before from a different sheet link. "
                        "Check that the Job ID is correct.")

    batch = (sharing.get_batch(db, job or {"_id": jkey}, destination.number, batch_id=destination.batch_id)
             if destination and destination.number is not None else None)
    resolver, apps, all_conflicts, people_count, skipped = _resolve_run(db, run, run_at, now, sheet_run=sheet_run)
    if skipped:
        warnings.append(f"{skipped} row(s) had no mobile, email or user id and were skipped.")
    try:
        counts = resolver.flush()
    except DuplicateKeyError as exc:
        raise IdentityClash(f"A student key was written by another process: {exc}") from exc

    added = removed = 0
    stage_stats = {s: run.stages[s].model_dump() for s in STAGES}
    sheet_ta_stats = stage_stats["TA"]
    sheet_sp_stats = stage_stats["SP"]
    managed = sheet_run or bool((job or {}).get("sharing_initialized"))
    if is_newest:
        stored = {app["student_id"]: app for app in db.applications.find({"job_key": jkey})}
        generation = sharing.ta_generation(job or {}) + 1
        if managed and not (job or {}).get("sharing_initialized"):
            legacy = list(stored.values())
            if destination is None and not any(app.get("stages", {}).get("SP") for app in legacy):
                legacy = [{"student_id": sid, "stages": a["stages"], "ta_generation": generation}
                          for sid, a in apps.items() if a["stages"].get("TA")]
            sharing.seed_baseline(db, {"_id": jkey, "ta_generation": generation}, legacy, now)
        confirmed = sharing.confirmed_profiles(db, jkey) if managed else {}
        new_ta, new_sp = _sheet_batch_rows(apps, stored, sharing.latest_sp_run_id(job or {}), set(confirmed))
        batch_ids = new_ta | new_sp
        if destination and destination.mode == "new":
            upload_key = f"sheet:{run.run_id}"
            batch = db.sharing_batches.find_one({"job_key": jkey, "upload_key": upload_key})
            if not batch and batch_ids:
                batch = sharing.create_draft(db, {**(job or {}), "_id": jkey, "sharing_initialized": True},
                                             user, force_new=True, upload_key=upload_key)
        ops = []
        batch_candidates = []
        for sid, app in apps.items():
            previous = stored.get(sid, {})
            ident = f"{jkey}:{sid}"
            details = _application_details(app, previous, sheet_run=sheet_run)
            existing_ta = bool(previous.get("stages", {}).get("TA"))
            ta_generation = previous.get("ta_generation", 0 if existing_ta else generation)
            ta_first_seen_at = previous.get("ta_first_seen_at") or (previous.get("run_at") if existing_ta else now)
            document = {
                "_id": ident, "job_key": jkey, "job_id": run.job_id, "student_id": sid,
                **details, "manual_stages": previous.get("manual_stages", {}),
                **({"remarks": previous["remarks"]} if previous.get("remarks") else {}),
                "run_id": run.run_id, "run_at": run_at, "updated_at": now,
            }
            if details["stages"].get("TA") or "ta_generation" in previous or existing_ta:
                document.update(ta_generation=ta_generation, ta_first_seen_at=ta_first_seen_at)
            if document["manual_stages"].get("TA") and app["stages"].get("TA"):
                document["sheet_ta_run_id"] = run.run_id
            if managed:
                if ta_only:
                    document.update({key: previous[key] for key in ("sheet_sp", "sheet_sp_run_id") if key in previous})
                else:
                    document.update(sheet_sp=details["stages"]["SP"], sheet_sp_run_id=run.run_id)
                if sid not in confirmed:
                    manual_sp = previous.get("manual_sp")
                    proposal = (batch["number"] if batch and sid in new_sp and not manual_sp
                                else previous.get("proposed_sharing_batch"))
                    if manual_sp:
                        document["manual_sp"] = manual_sp
                    if proposal and (manual_sp or document.get("sheet_sp")):
                        document["proposed_sharing_batch"] = proposal
                document.update(sharing.projected_stages(document, confirmed.get(sid)))
            if batch and sid in batch_ids:
                batch_candidates.append(document)
            ops.append(ReplaceOne({"_id": ident}, document, upsert=True))
        if batch:
            sharing.add_members(db, batch, batch_candidates)
        for i in range(0, len(ops), 1000):
            added += db.applications.bulk_write(ops[i:i + 1000], ordered=False).upserted_count
        # Students who were in the old run of this job but not in this one.
        if not keep_missing_applications:
            field = "stages" if sheet_run else "manual_stages"
            removed = db.applications.delete_many({
                "job_key": jkey, "run_id": {"$ne": run.run_id}, "remarks": {"$in": [None, ""]},
                "manual_stages.TA": None,
                "manual_sp": None,
                **({"sheet_sp": None} if ta_only else {}),
                **({"student_id": {"$nin": list(confirmed)}} if managed else {}),
                **{f"{field}.{stage}": None for stage in MANUAL_STAGE_LABELS},
            }).deleted_count
        if managed or any(app.get("manual_stages") for app in stored.values()):
            stage_stats = _manual_stage_stats(stage_stats, list(db.applications.find({"job_key": jkey})),
                                              include_sp=managed, run_id=run.run_id)
        if managed and any(a["stages"].get("SP") and sid not in confirmed for sid, a in apps.items()):
            warnings.append("Review the new SP rows in the job’s Sharing batches tab before confirming who was shared.")

    # 3. Conflicts (each one is stored once and counted every time it shows up again).
    _record_conflicts(db, all_conflicts.values(), run.job_id, now)

    summary = {
        "rows_received": len(run.candidates), "rows_skipped": skipped, "people_in_run": people_count,
        **counts, "applications": len(apps) if is_newest else 0,
        "applications_added": added, "applications_removed": removed, "identity_conflicts": len(all_conflicts),
        **({"batch_number": batch["number"]} if batch else {}),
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
        **({"sheet_sp_stats": sheet_sp_stats, "sheet_ta_stats": sheet_ta_stats} if managed else {}),
        "save_summary": summary,
    })
    if is_newest:
        db.job_stats.update_many({"job_key": jkey, "_id": {"$ne": run.run_id}, "is_latest": True},
                                 {"$set": {"is_latest": False}})

    # 5. Job document.
    job_set = {"job_id": run.job_id, "updated_at": now}
    if is_newest:
        job_set.update(latest_run_id=run.run_id, latest_run_at=run_at, sheet_title=run.sheet_title, ta_generation=generation,
                       sheet_url=run.sheet_url)
        if managed:
            job_set["sharing_initialized"] = True
            job_set["latest_sp_run_id"] = sharing.latest_sp_run_id(job or {}) if ta_only else run.run_id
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
