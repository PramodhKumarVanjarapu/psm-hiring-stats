import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import { DeleteConfirmation, DeleteRecordDialog } from "../components/DeleteRecord";
import { Button, Dialog, Empty, ErrorNote, Field, Input, Loading, Note, Pager, Select } from "../components/ui";
import { TrackerStatus, useDriveCandidates, useRefreshTracker, useRoundOptions } from "./common";
import {
  ATTENDANCE, NEXT_ROUND_RESULT, RESULTS, TRACKER, auditTime, resultLabel, roundLabel, todayIST,
  type Application, type Attempt, type AttemptDetail, type Attendance, type Drive, type JobCandidate, type Result,
} from "./types";

type Close = { onClose: () => void };
export type ScheduleDefaults = { jobId?: string; student?: JobCandidate; round?: string; date?: string; singleCandidate?: boolean };

function SaveActions({ onClose, busy, disabled, label }: Close & { busy: boolean; disabled?: boolean; label: string }) {
  return (
    <div className="flex justify-end gap-2">
      <Button type="button" onClick={onClose} disabled={busy}>Cancel</Button>
      <Button type="submit" variant="primary" disabled={busy || disabled}>{busy ? "Saving…" : label}</Button>
    </div>
  );
}

export function ScheduleDialog({ defaults, onClose, onScheduled }: Close & {
  defaults: ScheduleDefaults; onScheduled?: (date: string) => void;
}) {
  const singleCandidate = defaults.singleCandidate ? defaults.student : undefined;
  const [jobId, setJobId] = useState(defaults.jobId ?? "");
  const [round, setRound] = useState(defaults.round ?? "");
  const [date, setDate] = useState(defaults.date ?? todayIST());
  const [search, setSearch] = useState("");
  const [skip, setSkip] = useState(0);
  const [selected, setSelected] = useState<JobCandidate[]>(defaults.student ? [defaults.student] : []);
  const [conflicts, setConflicts] = useState<string[]>([]);
  const refresh = useRefreshTracker();
  const drives = useQuery({ queryKey: ["interviews", "drives"], queryFn: () => api<Drive[]>(TRACKER + "/drives") });
  const students = useDriveCandidates(singleCandidate ? "" : jobId, search, 25, skip);
  const catalog = useRoundOptions();
  const roundOptions: readonly string[] = selected.length
    ? selected[0].schedulable_rounds.filter((value) => selected.every((student) => student.schedulable_rounds.includes(value)))
    : [];
  const selectedRound = roundOptions.includes(round) ? round : roundOptions[0] ?? "";
  const save = useMutation({
    mutationFn: () => api<{ items: { student_id: string; status: "Scheduled" | "Already scheduled" | "Conflict" }[] }>(
      TRACKER + "/schedule", {
        method: "POST", body: { job_id: jobId, round: selectedRound, scheduled_date: date, student_ids: selected.map((s) => s.student_id) },
      },
    ),
    onSuccess: ({ items }) => {
      void refresh();
      const failed = items.filter((item) => item.status === "Conflict").map((item) => item.student_id);
      setConflicts(failed);
      if (failed.length) {
        setSelected((current) => current.filter((student) => failed.includes(student.student_id)));
      } else {
        onScheduled?.(date);
        onClose();
      }
    },
  });
  const toggle = (student: JobCandidate) => setSelected((current) =>
    current.some((s) => s.student_id === student.student_id)
      ? current.filter((s) => s.student_id !== student.student_id) : [...current, student],
  );
  const activeDrives = drives.data?.filter((drive) => drive.status === "Active") ?? [];
  const job = drives.data?.find((drive) => drive.job_id === jobId);
  const canSave = !!selected.length && !!selectedRound && job?.status === "Active";
  const setDrive = (value: string) => {
    setJobId(value);
    setRound("");
    setSearch("");
    setSkip(0);
    setSelected([]);
    setConflicts([]);
    save.reset();
  };
  const close = () => { if (!save.isPending) onClose(); };
  return (
    <Dialog open onClose={close} title={singleCandidate ? "Schedule interview" : "Schedule interviews"} wide={!singleCandidate}>
      <form className="space-y-4" onSubmit={(event) => {
        event.preventDefault();
        if (canSave && !save.isPending) save.mutate();
      }}>
        {drives.error && <ErrorNote error={drives.error} />}
        {singleCandidate ? (
          <>
            <div>
              <p className="text-sm font-medium">Candidate</p>
              <p>{singleCandidate.name} <span className="text-sm text-muted">{singleCandidate.student_id}</span></p>
              <p className="text-sm text-muted">{[jobId, job?.company, job?.role].filter(Boolean).join(" · ")}</p>
            </div>
            {job?.status === "Closed" && <Note>Reopen this drive before scheduling.</Note>}
          </>
        ) : (
          <>
            {!drives.isLoading && !drives.error && !activeDrives.length && <Note>Save a job in Jobs or reopen an existing drive before scheduling.</Note>}
            <Field label="Job">
              <Select required value={jobId} disabled={save.isPending} onChange={(event) => setDrive(event.target.value)}>
                <option value="">Select an active job</option>
                {activeDrives.map((drive) => (
                  <option key={drive.job_id} value={drive.job_id}>{[drive.job_id, drive.company, drive.role].filter(Boolean).join(" · ")}</option>
                ))}
              </Select>
            </Field>
          </>
        )}
        <div className="grid grid-cols-2 gap-3">
          <Field label="Round">
            <Select required disabled={!roundOptions.length || save.isPending} value={selectedRound}
              onChange={(event) => setRound(event.target.value)}>
              {!selectedRound && <option value="">{singleCandidate ? "No round ready to schedule" : selected.length ? "No shared round" : "Select candidates first"}</option>}
              {roundOptions.map((value) => <option key={value} value={value}>{roundLabel(value, catalog.data)}</option>)}
            </Select>
          </Field>
          <Field label="Scheduled date (IST)"><Input type="date" required value={date} onChange={(event) => setDate(event.target.value)} /></Field>
        </div>
        {!singleCandidate && (
          <>
            <Field label="Find job candidates">
              <Input type="search" placeholder="Student ID or name" value={search} disabled={!jobId}
                onChange={(event) => { setSearch(event.target.value); setSkip(0); }} />
            </Field>
            {jobId && <div className="max-h-48 overflow-auto rounded-md border border-line">
              {students.error ? <ErrorNote error={students.error} /> : students.isLoading ? <Loading /> :
                !students.data?.items.length ? <Empty title={search ? "No matching candidates" : "No candidates on this job"} /> : (
                  students.data.items.map((student) => {
                    const checked = selected.some((s) => s.student_id === student.student_id);
                    const ready = student.schedulable_rounds.length > 0;
                    return (
                      <label key={student.student_id} className="flex items-center gap-2 border-b border-line px-3 py-2 last:border-0">
                        <input type="checkbox" checked={checked} disabled={!checked && (!ready || selected.length >= 100)} onChange={() => toggle(student)} />
                        {student.name} <span className="text-xs text-muted">{student.student_id} · {student.product}</span>
                        <span className="ml-auto text-xs text-muted">{ready
                          ? roundLabel(student.schedulable_rounds[0], catalog.data) : "No round ready to schedule"}</span>
                      </label>
                    );
                  })
                )}
            </div>}
            {students.data && <Pager total={students.data.total} skip={skip} limit={25} onChange={setSkip} />}
            <div>
              <p className="mb-1 text-sm text-muted" aria-live="polite">{selected.length} selected{selected.length === 100 && " · Batch limit reached"}</p>
              <div className="flex max-h-20 flex-wrap gap-1 overflow-auto">
                {selected.map((s) => (
                  <button key={s.student_id} type="button" className="rounded bg-sunken px-2 py-1 text-xs hover:text-primary"
                    aria-label={"Remove " + s.name + " (" + s.student_id + ")"} onClick={() => toggle(s)}>
                    {s.student_id} ×
                  </button>
                ))}
              </div>
            </div>
            {selected.length > 0 && !roundOptions.length && <Note tone="warn">Choose students who are ready for the same round.</Note>}
          </>
        )}
        {conflicts.length > 0 && <Note tone="warn">{singleCandidate
          ? "The application changed while you were scheduling. Review it and try again."
          : `Review these applications and retry scheduling ${conflicts.join(", ")}. Other students were scheduled.`}</Note>}
        {save.error && <ErrorNote error={save.error} />}
        <SaveActions onClose={close} busy={save.isPending} disabled={!canSave} label="Schedule" />
      </form>
    </Dialog>
  );
}

const textareaClass = "w-full rounded-md border border-line bg-surface px-3 py-2 text-sm";
const changeLabels: Record<string, string> = {
  attendance: "Attendance", result: "Result", next_round: "Next round", feedback: "Feedback",
  rejection_reason: "Rejection reason", final_outcome: "Final outcome", later_rounds: "Later rounds",
};

function AttemptAudit({ attempt }: { attempt: AttemptDetail }) {
  return (
    <details className="rounded-md border border-line p-3">
      <summary className="cursor-pointer font-medium">Change history ({attempt.audit.length})</summary>
      <ol className="mt-2 max-h-56 space-y-3 overflow-auto">
        {[...attempt.audit].reverse().map((event, index) => (
          <li key={index} className="border-t border-line pt-2 text-xs">
            <div className="font-medium">{event.by} · {auditTime(event.at)}</div>
            {Object.entries(event.changes).map(([field, change]) => (
              <div key={field} className="mt-1 break-words text-muted">
                {changeLabels[field] ?? field} · {change.from ?? "Blank"} → {change.to ?? "Blank"}
              </div>
            ))}
          </li>
        ))}
      </ol>
    </details>
  );
}

export function AttemptDialog({ attempt, onClose }: Close & { attempt: Attempt }) {
  const { can } = useAuth();
  const path = TRACKER + "/applications/" + attempt.application_id + "/attempts/" + attempt.id;
  const detail = useQuery({ queryKey: ["interviews", "attempt", attempt.id], queryFn: () => api<AttemptDetail>(path) });
  return (
    <Dialog open onClose={onClose} title={(attempt.round_label ?? attempt.round) + " · " + attempt.scheduled_date + " IST"}>
      {detail.isLoading ? <Loading /> : detail.error ? <ErrorNote error={detail.error} /> : detail.data && (
        can("editor") ? (
          <AttemptForm key={detail.data.revision} attempt={detail.data} path={path} onClose={onClose} reload={detail.refetch} />
        ) : (
          <div className="space-y-3">
            <div className="flex flex-wrap gap-2">
              <TrackerStatus value={detail.data.display_attendance} />
              {detail.data.result && <TrackerStatus value={resultLabel(detail.data.result)} />}
            </div>
            {detail.data.next_round && <p>Next round · {detail.data.next_round_label ?? detail.data.next_round}</p>}
            {detail.data.feedback && <p className="whitespace-pre-wrap break-words">Feedback · {detail.data.feedback}</p>}
            {detail.data.rejection_reason && <p className="whitespace-pre-wrap break-words">Rejection reason · {detail.data.rejection_reason}</p>}
            <AttemptAudit attempt={detail.data} />
          </div>
        )
      )}
    </Dialog>
  );
}

function AttemptForm({ attempt, path, onClose, reload }: Close & {
  attempt: AttemptDetail; path: string; reload: () => void;
}) {
  const [attendance, setAttendance] = useState<Attendance>(attempt.attendance);
  const [result, setResult] = useState<Result>(resultLabel(attempt.result ?? "Result pending"));
  const [nextRound, setNextRound] = useState(attempt.next_round ?? "");
  const [feedback, setFeedback] = useState(attempt.feedback ?? "");
  const [reason, setReason] = useState(attempt.rejection_reason ?? "");
  const [deleting, setDeleting] = useState(false);
  const refresh = useRefreshTracker();
  const catalog = useRoundOptions();
  const nextRoundOptions = Array.from(new Set([
    ...attempt.next_round_options,
    ...((!attempt.is_current || !attempt.next_round_options.length) && attempt.next_round ? [attempt.next_round] : []),
  ]));
  const selectedNextRound = nextRoundOptions.includes(nextRound) ? nextRound : nextRoundOptions[0];
  const advances = attendance === "Attended" && result === "Selected" && !!selectedNextRound;
  const save = useMutation({
    mutationFn: () => api<AttemptDetail>(path, {
      method: "PUT",
      body: {
        revision: attempt.revision, attendance, feedback,
        result: attendance === "Attended" ? (advances ? NEXT_ROUND_RESULT : result) : null,
        next_round: advances ? selectedNextRound : null,
        rejection_reason: attendance === "Attended" && result === "Rejected" ? reason : null,
      },
    }),
    onSuccess: () => { void refresh(); onClose(); },
  });
  const future = attempt.scheduled_date > todayIST();
  if (deleting) {
    return (
      <DeleteConfirmation path={path} revision={attempt.revision} label="Delete interview"
        description="This removes the attempt and its change history. Deleting the last attempt also removes a pending application or one closed by an interview rejection."
        onClose={() => setDeleting(false)} onDeleted={onClose} />
    );
  }
  return (
    <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); save.mutate(); }}>
      <Field label="Attendance" hint={attempt.display_attendance === "Attendance unrecorded" ? "Attendance unrecorded for this date." : undefined}>
        <Select value={attendance} onChange={(event) => setAttendance(event.target.value as Attendance)}>
          {ATTENDANCE.filter((value) => value !== "Scheduled" || attempt.is_current || attempt.attendance === "Scheduled").map((value) => (
            <option key={value} disabled={future && (value === "Attended" || value === "No-show")}>{value}</option>
          ))}
        </Select>
      </Field>
      {attendance === "Attended" && (
        <Field label="Result">
          <Select value={result} onChange={(event) => setResult(event.target.value as Result)}>
            {RESULTS.map((value) => <option key={value}>{value}</option>)}
          </Select>
        </Field>
      )}
      {advances && (
        <Field label="Next round">
          <Select required value={selectedNextRound} onChange={(event) => setNextRound(event.target.value)}>
            {nextRoundOptions.map((value) => <option key={value} value={value}>{roundLabel(value, catalog.data)}</option>)}
          </Select>
        </Field>
      )}
      <Field label="Feedback (optional)">
        <textarea className={textareaClass} rows={2} maxLength={2000} value={feedback} onChange={(event) => setFeedback(event.target.value)} />
      </Field>
      {attendance === "Attended" && result === "Rejected" && (
        <Field label="Rejection reason (optional)">
          <textarea className={textareaClass} rows={2} maxLength={2000} value={reason} onChange={(event) => setReason(event.target.value)} />
        </Field>
      )}
      <AttemptAudit attempt={attempt} />
      {save.error && <ErrorNote error={save.error} />}
      {save.error instanceof ApiError && save.error.status === 409 &&
        <Button type="button" onClick={() => { save.reset(); reload(); }}>Reload current attempt</Button>}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Button type="button" variant="ghost" className="text-bad" disabled={save.isPending} onClick={() => setDeleting(true)}>Delete interview</Button>
        <SaveActions onClose={onClose} busy={save.isPending} label="Save interview" />
      </div>
    </form>
  );
}

export function DeleteApplicationDialog({ app, onClose }: Close & { app: Application }) {
  return (
    <DeleteRecordDialog title={"Delete application for " + app.name + "?"}
      path={TRACKER + "/applications/" + app.id} revision={app.revision} label="Delete application"
      description={"This removes the interview application for " + app.job_id + ", including its interviews, change history, and final outcome."}
      onClose={onClose} onDeleted={onClose} />
  );
}

export function OutcomeDialog({ app, onClose }: Close & { app: Application }) {
  const [outcome, setOutcome] = useState<"Hired" | "Not hired" | "">("");
  const [note, setNote] = useState("");
  const refresh = useRefreshTracker();
  const save = useMutation({
    mutationFn: () => api(TRACKER + "/applications/" + app.id + "/outcome", {
      method: "PUT", body: { revision: app.revision, outcome, note },
    }),
    onSuccess: () => { void refresh(); onClose(); },
    onError: (error) => { if (error instanceof ApiError && error.status === 409) void refresh(); },
  });
  return (
    <Dialog open onClose={onClose} title="Record final outcome">
      <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); save.mutate(); }}>
        <p>{[app.name, app.company, app.job_id].filter(Boolean).join(" · ")}</p>
        <Field label="Final outcome">
          <Select required value={outcome} onChange={(event) => setOutcome(event.target.value as typeof outcome)}>
            <option value="">Select an outcome</option>
            <option>Hired</option><option>Not hired</option>
          </Select>
        </Field>
        <Field label="Note (optional)">
          <textarea className={textareaClass} rows={2} maxLength={2000} value={note} onChange={(event) => setNote(event.target.value)} />
        </Field>
        {save.error && <ErrorNote error={save.error} />}
        <SaveActions onClose={onClose} busy={save.isPending} disabled={!outcome} label="Save final outcome" />
      </form>
    </Dialog>
  );
}
