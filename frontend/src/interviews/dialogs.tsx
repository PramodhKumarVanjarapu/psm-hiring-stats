import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import { DeleteConfirmation, DeleteRecordDialog } from "../components/DeleteRecord";
import { Button, Dialog, ErrorNote, Field, Input, Loading, Note, Pager, Select } from "../components/ui";
import { TrackerStatus, useRefreshTracker, useRoundOptions } from "./common";
import {
  ATTENDANCE, NEXT_ROUND_RESULT, RESULTS, TRACKER, auditTime, resultLabel, roundLabel, todayIST,
  type Application, type Attempt, type AttemptDetail, type Attendance, type Drive, type JobCandidate, type Result,
} from "./types";

type Close = { onClose: () => void };
export type ScheduleDefaults = { jobId?: string; student?: JobCandidate; round?: string; date?: string };
type PhoneMatch = {
  line: number;
  phone: string | null;
  status: "Matched" | "Duplicate number" | "Invalid phone number" | "No round ready to schedule" | "Not a candidate for this job";
  candidate: JobCandidate | null;
};
const textareaClass = "w-full rounded-md border border-line bg-surface px-3 py-2 text-sm";

function SaveActions({ onClose, busy, disabled, label }: Close & { busy: boolean; disabled?: boolean; label: string }) {
  return (
    <div className="flex justify-end gap-2">
      <Button type="button" onClick={onClose} disabled={busy}>Cancel</Button>
      <Button type="submit" variant="primary" disabled={busy || disabled}>{busy ? "Saving…" : label}</Button>
    </div>
  );
}

function JobPicker({ jobs, selectedJob, disabled, onSelect }: {
  jobs: Drive[];
  selectedJob: Drive | undefined;
  disabled: boolean;
  onSelect: (jobId: string) => void;
}) {
  const [search, setSearch] = useState<string | null>(null);
  const [skip, setSkip] = useState(0);
  const limit = 8;
  const searching = !selectedJob || search !== null;
  const terms = (search ?? "").trim().toLowerCase().split(/\s+/);
  const matches = jobs.filter((job) => {
    const details = [job.company, job.role, job.job_id].join(" ").toLowerCase();
    return terms.every((term) => details.includes(term));
  });
  const pageStart = Math.min(skip, Math.max(0, Math.floor((matches.length - 1) / limit) * limit));
  const select = (job: Drive) => {
    setSearch(null);
    setSkip(0);
    if (job.job_id !== selectedJob?.job_id) onSelect(job.job_id);
  };

  return (
    <div className="space-y-2">
      {selectedJob && (
        <div className="flex items-center justify-between gap-3 rounded-md border border-line px-3 py-2">
          <div className="min-w-0 break-words text-sm">
            <div className="font-medium">{selectedJob.company || selectedJob.job_id}</div>
            <div className="text-xs text-muted">
              {[selectedJob.company && selectedJob.job_id, selectedJob.role].filter(Boolean).join(" · ")}
            </div>
          </div>
          <Button type="button" variant="ghost" className="shrink-0" disabled={disabled}
            onClick={() => { setSearch(searching ? null : ""); setSkip(0); }}>
            {searching ? "Cancel job change" : "Change job"}
          </Button>
        </div>
      )}
      {searching && (
        <>
          <Field label="Job">
            <Input type="search" autoComplete="off" autoFocus={!!selectedJob} disabled={disabled}
              placeholder="Search by company, role, or Job ID" value={search ?? ""}
              onChange={(event) => { setSearch(event.target.value); setSkip(0); }}
              onKeyDown={(event) => {
                if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
                event.preventDefault();
                if (matches.length === 1) select(matches[0]);
              }} />
          </Field>
          {matches.length ? (
            <>
              <ul key={JSON.stringify([search, pageStart])} aria-label="Matching active jobs"
                className="max-h-44 overflow-auto rounded-md border border-line">
                {matches.slice(pageStart, pageStart + limit).map((job) => (
                  <li key={job.job_id} className="border-b border-line last:border-0">
                    <button type="button" disabled={disabled}
                      className="block w-full break-words px-3 py-2 text-left text-sm hover:bg-sunken focus-visible:bg-sunken disabled:opacity-50"
                      onClick={() => select(job)}>
                      <span className="font-medium">{job.company || job.job_id}</span>
                      <span className="ml-2 text-xs text-muted">
                        {[job.company && job.job_id, job.role].filter(Boolean).join(" · ")}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
              <Pager total={matches.length} skip={pageStart} limit={limit} onChange={setSkip} />
            </>
          ) : !!jobs.length && <p role="status" className="text-sm text-muted">No matching active jobs.</p>}
        </>
      )}
    </div>
  );
}

export function ScheduleDialog({ defaults, onClose, onScheduled }: Close & {
  defaults: ScheduleDefaults; onScheduled?: (date: string) => void;
}) {
  const singleCandidate = defaults.student;
  const [jobId, setJobId] = useState(defaults.jobId ?? "");
  const [round, setRound] = useState(defaults.round ?? "");
  const [date, setDate] = useState(defaults.date ?? todayIST());
  const [phoneNumbers, setPhoneNumbers] = useState("");
  const [selected, setSelected] = useState<JobCandidate[]>(singleCandidate ? [singleCandidate] : []);
  const [conflicts, setConflicts] = useState<string[]>([]);
  const refresh = useRefreshTracker();
  const drives = useQuery({ queryKey: ["interviews", "drives"], queryFn: () => api<Drive[]>(TRACKER + "/drives") });
  const catalog = useRoundOptions();
  const lookup = useMutation({
    mutationFn: () => api<{ items: PhoneMatch[] }>(TRACKER + "/drives/" + encodeURIComponent(jobId) + "/candidates/lookup", {
      method: "POST", body: { phone_numbers: phoneNumbers },
    }),
    onSuccess: ({ items }) => setSelected(items.flatMap((item) =>
      item.status === "Matched" && item.candidate ? [item.candidate] : [],
    )),
  });
  const phoneMatches = lookup.data?.items ?? [];
  const hasUnresolvedNumbers = phoneMatches.some((item) => item.status !== "Matched" && item.status !== "Duplicate number");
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
  const activeDrives = drives.data?.filter((drive) => drive.status === "Active") ?? [];
  const job = drives.data?.find((drive) => drive.job_id === jobId);
  const busy = save.isPending || lookup.isPending;
  const canSave = !!selected.length && !!selectedRound && !hasUnresolvedNumbers && job?.status === "Active";
  const setBatch = (value: string) => {
    setPhoneNumbers(value);
    setSelected([]);
    setConflicts([]);
    lookup.reset();
    save.reset();
  };
  const setDrive = (value: string) => {
    setJobId(value);
    setRound("");
    setBatch("");
  };
  const close = () => { if (!busy) onClose(); };
  return (
    <Dialog open onClose={close} title={singleCandidate ? "Schedule interview" : "Schedule interviews"} wide={!singleCandidate}>
      <form className="space-y-4" onSubmit={(event) => {
        event.preventDefault();
        if (canSave && !busy) save.mutate();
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
            <JobPicker jobs={activeDrives} selectedJob={job?.status === "Active" ? job : undefined}
              disabled={busy || drives.isLoading} onSelect={setDrive} />
          </>
        )}
        {!singleCandidate && (
          <>
            <Field label="Candidate phone numbers" hint={job?.status === "Active"
              ? "Paste one mobile number per line, up to 100. You can include +91."
              : "Choose an active job first."}>
              <textarea className={textareaClass} rows={5} value={phoneNumbers} disabled={job?.status !== "Active" || busy}
                onChange={(event) => setBatch(event.target.value)} />
            </Field>
            <Button type="button" disabled={job?.status !== "Active" || busy || !phoneNumbers.trim()} onClick={() => {
              setSelected([]);
              setConflicts([]);
              save.reset();
              lookup.mutate();
            }}>{lookup.isPending ? "Checking…" : "Check candidates"}</Button>
            {lookup.error && <ErrorNote error={lookup.error} />}
            {phoneMatches.length > 0 && (
              <div>
                <p className="mb-2 text-sm text-muted" role="status">{selected.length} ready to schedule</p>
                <ul aria-label="Candidate phone lookup results" className="max-h-48 overflow-auto rounded-md border border-line">
                  {phoneMatches.map(({ line, phone, status, candidate }) => (
                    <li key={line} className="flex flex-wrap justify-between gap-2 border-b border-line px-3 py-2 text-sm last:border-0">
                      <span>{candidate ? candidate.name + " · " + phone : "Line " + line + (phone ? " · " + phone : "")}</span>
                      <span className="text-muted">{candidate && status === "Matched"
                        ? candidate.schedulable_rounds.map((value) => roundLabel(value, catalog.data)).join(", ") : status}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {hasUnresolvedNumbers && <Note tone="warn">Correct or remove the flagged numbers, then check again.</Note>}
            {selected.length > 0 && !roundOptions.length && <Note tone="warn">Use one batch per round. The checked candidates are ready for different rounds.</Note>}
          </>
        )}
        <div className="grid grid-cols-2 gap-3">
          <Field label="Round">
            <Select required disabled={!roundOptions.length || busy} value={selectedRound}
              onChange={(event) => setRound(event.target.value)}>
              {!selectedRound && <option value="">{singleCandidate ? "No round ready to schedule" : selected.length ? "No shared round" : "Check candidates first"}</option>}
              {roundOptions.map((value) => <option key={value} value={value}>{roundLabel(value, catalog.data)}</option>)}
            </Select>
          </Field>
          <Field label="Scheduled date (IST)"><Input type="date" required value={date} disabled={save.isPending} onChange={(event) => setDate(event.target.value)} /></Field>
        </div>
        {conflicts.length > 0 && <Note tone="warn">{singleCandidate
          ? "The application changed while you were scheduling. Review it and try again."
          : `Review these applications and retry scheduling ${conflicts.join(", ")}.`}</Note>}
        {save.error && <ErrorNote error={save.error} />}
        <SaveActions onClose={close} busy={save.isPending} disabled={!canSave || lookup.isPending} label="Schedule" />
      </form>
    </Dialog>
  );
}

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
