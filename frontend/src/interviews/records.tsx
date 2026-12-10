import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { DeleteRecordDialog } from "../components/DeleteRecord";
import { Button, Dialog, Empty, ErrorNote, Field, Figure, Input, Loading, PageHeader, Pager, Panel, Section, Select, Table, Td, Th } from "../components/ui";
import type { Paged } from "../types";
import { ApplicationRow, DriveLink, StudentLink, TrackerStatus, useDriveCandidates, useRefreshTracker } from "./common";
import { AttemptDialog, DeleteApplicationDialog, OutcomeDialog, ScheduleDialog, type ScheduleDefaults } from "./dialogs";
import { AttemptTable, InterviewReport } from "./reports";
import {
  ACTIVE_STATUSES, TRACKER, TRACKER_PATH, auditTime, type ActiveStatus, type Application, type Attempt,
  type AttemptReport, type Drive, type DriveProfile, type DriveStatus, type FinalOutcome, type Funnel,
  type StudentProfile, type TrackerStudent,
} from "./types";

const linkStyle = "text-sm font-medium text-primary hover:underline";

export function TrackerStudentsPage() {
  const [search, setSearch] = useState("");
  const [skip, setSkip] = useState(0);
  const limit = 50;
  const students = useQuery({
    queryKey: ["interviews", "students", search, limit, skip],
    queryFn: () => api<Paged<TrackerStudent>>(TRACKER + "/students", { query: { q: search, limit, skip } }),
    placeholderData: keepPreviousData,
  });
  return (
    <>
      <PageHeader title="Student Profiles" />
      <div className="mb-4 max-w-sm">
        <Input type="search" aria-label="Search by Student ID or name" placeholder="Search by Student ID or name"
          value={search} onChange={(event) => { setSearch(event.target.value); setSkip(0); }} />
      </div>
      {students.isLoading ? <Loading /> : students.error ? <ErrorNote error={students.error} /> :
        !students.data?.items.length ? <Empty title="No students found" /> : (
          <>
            <Table head={["Student", "Student ID", "Product"]}>
              {students.data.items.map((student) => (
                <tr key={student.student_id}>
                  <Td><Link className={linkStyle} to={encodeURIComponent(student.student_id)}>{student.name}</Link></Td>
                  <Td>{student.student_id}</Td><Td>{student.product}</Td>
                </tr>
              ))}
            </Table>
            <Pager total={students.data.total} skip={skip} limit={limit} onChange={setSkip} />
          </>
        )}
    </>
  );
}

function canSchedule(app: Application) {
  return app.schedulable_rounds.length > 0;
}

function scheduleFor(app: Application): ScheduleDefaults {
  return { jobId: app.job_id, student: app, round: app.schedulable_rounds[0] };
}

export function TrackerStudentPage() {
  const { sid = "" } = useParams();
  const { can } = useAuth();
  const navigate = useNavigate();
  const [scheduling, setScheduling] = useState<ScheduleDefaults | null>(null);
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [outcomeId, setOutcomeId] = useState<string | null>(null);
  const [deleteId, setDeleteId] = useState<string | null>(null);
  const [deletingStudent, setDeletingStudent] = useState(false);
  const profile = useQuery({
    queryKey: ["interviews", "student", sid],
    queryFn: () => api<StudentProfile>(TRACKER + "/students/" + encodeURIComponent(sid)),
  });
  if (profile.isLoading) return <Loading />;
  if (profile.error) return <ErrorNote error={profile.error} />;
  if (!profile.data) return null;
  const student = profile.data;
  const outcomeApp = student.applications.find((app) => app.id === outcomeId);
  const deleteApp = student.applications.find((app) => app.id === deleteId);
  return (
    <>
      <Link to={TRACKER_PATH + "/students"} className={linkStyle}>Student profiles</Link>
      <div className="mt-3">
        <PageHeader title={student.name} sub={student.student_id + " · " + student.product}
          actions={can("admin") && (
            <Button type="button" variant="ghost" className="text-bad" onClick={() => setDeletingStudent(true)}>Delete student</Button>
          )} />
      </div>
      <Section title="Applications and interview history">
        {!student.applications.length && <Empty title="No interviews scheduled yet" />}
        <div className="space-y-4">
          {student.applications.map((app) => (
            <Panel key={app.id} className="space-y-3 p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <DriveLink jobId={app.job_id} company={app.company} role={app.role} />
                  <div className="mt-3 flex flex-wrap items-center gap-2">
                    <span className="font-medium">{app.current_round}</span>
                    {app.current_status !== app.final_outcome && <TrackerStatus value={app.current_status} />}
                    <TrackerStatus value={app.final_outcome} />
                  </div>
                </div>
                {can("editor") && (
                  <div className="flex flex-wrap gap-2">
                    {canSchedule(app) && <Button type="button" onClick={() => setScheduling(scheduleFor(app))}>Schedule {app.current_round}</Button>}
                    {app.final_outcome === "Pending" && <Button type="button" onClick={() => setOutcomeId(app.id)}>Record outcome</Button>}
                    <Button type="button" variant="ghost" className="text-bad" onClick={() => setDeleteId(app.id)}>Delete application</Button>
                  </div>
                )}
              </div>
              {app.decision && (
                <p className="whitespace-pre-wrap break-words text-xs text-muted">
                  Recorded by {app.decision.by} · {auditTime(app.decision.at)}{app.decision.note && " · " + app.decision.note}
                </p>
              )}
              <AttemptTable attempts={app.attempts} onOpen={setAttempt} />
            </Panel>
          ))}
        </div>
      </Section>
      {scheduling && <ScheduleDialog defaults={scheduling} onClose={() => setScheduling(null)} />}
      {outcomeApp && <OutcomeDialog app={outcomeApp} onClose={() => setOutcomeId(null)} />}
      {deleteApp && <DeleteApplicationDialog app={deleteApp} onClose={() => setDeleteId(null)} />}
      {attempt && <AttemptDialog attempt={attempt} onClose={() => setAttempt(null)} />}
      {deletingStudent && (
        <DeleteRecordDialog title={"Delete " + student.name + "?"} label="Delete student" confirmation={student.student_id}
          path={"/api/v1/students/" + encodeURIComponent(student.student_id)}
          description="This removes the student from Students, job candidate lists, and the Interview Tracker, including all of their interviews and outcomes."
          onClose={() => setDeletingStudent(false)} onDeleted={() => navigate(TRACKER_PATH + "/students")} />
      )}
    </>
  );
}

function DriveForm({ drive, onClose }: { drive: Drive; onClose: () => void }) {
  const [openings, setOpenings] = useState(String(drive.openings ?? ""));
  const [status, setStatus] = useState(drive.status);
  const refresh = useRefreshTracker();
  const save = useMutation({
    mutationFn: () => api<Drive>(TRACKER + "/drives/" + encodeURIComponent(drive.job_id), {
      method: "PUT", body: { openings: openings === "" ? null : Number(openings), status },
    }),
    onSuccess: () => {
      void refresh();
      onClose();
    },
  });
  return (
    <Dialog open onClose={onClose} title={"Edit drive " + drive.job_id}>
      <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); save.mutate(); }}>
        <Field label="Drive status">
          <Select value={status} onChange={(event) => setStatus(event.target.value as DriveStatus)}>
            <option>Active</option><option>Closed</option>
          </Select>
        </Field>
        <Field label="Openings"><Input type="number" min={0} step={1} value={openings} onChange={(event) => setOpenings(event.target.value)} /></Field>
        {save.error && <ErrorNote error={save.error} />}
        <div className="flex justify-end gap-2">
          <Button type="button" onClick={onClose} disabled={save.isPending}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={save.isPending}>{save.isPending ? "Saving…" : "Save drive"}</Button>
        </div>
      </form>
    </Dialog>
  );
}

export function HiringDrivesPage() {
  const drives = useQuery({ queryKey: ["interviews", "drives"], queryFn: () => api<Drive[]>(TRACKER + "/drives") });
  return (
    <>
      <PageHeader title="Hiring Drives" />
      {drives.isLoading ? <Loading /> : drives.error ? <ErrorNote error={drives.error} /> :
        !drives.data?.length ? <Empty title="No saved jobs"><Link to="/jobs" className={linkStyle}>Go to Jobs</Link></Empty> : (
          <Table head={["Drive", "Status", <Th num>Openings</Th>, <Th num>Active applications</Th>, <Th num>Hired</Th>, <Th num>Not hired</Th>, "Hiring outcome"]}>
            {drives.data.map((drive) => (
              <tr key={drive.job_id}>
                <Td><DriveLink jobId={drive.job_id} company={drive.company} role={drive.role} /></Td>
                <Td><TrackerStatus value={drive.status} /></Td>
                <Td num>{drive.openings ?? "—"}</Td>
                <Td num>{drive.active_applications}</Td>
                <Td num>{drive.hired}</Td>
                <Td num>{drive.not_hired}</Td>
                <Td><TrackerStatus value={drive.hiring_outcome} /></Td>
              </tr>
            ))}
          </Table>
        )}
    </>
  );
}

function JobCandidates({ jobId }: { jobId: string }) {
  const [search, setSearch] = useState("");
  const [skip, setSkip] = useState(0);
  const limit = 15;
  const candidates = useDriveCandidates(jobId, search, limit, skip);
  return (
    <Section title="Job candidates" aside={candidates.data && candidates.data.total + " candidates"}>
      <Input type="search" className="mb-3 max-w-sm" aria-label="Search job candidates" placeholder="Student ID or name"
        value={search} onChange={(event) => { setSearch(event.target.value); setSkip(0); }} />
      {candidates.isLoading ? <Loading /> : candidates.error ? <ErrorNote error={candidates.error} /> :
        !candidates.data?.items.length ? <Empty title={search ? "No matching candidates" : "No candidates on this job"} /> : (
          <>
            <Table head={["Student"]}>
              {candidates.data.items.map((student) => (
                <tr key={student.student_id}><Td><StudentLink student={student} /></Td></tr>
              ))}
            </Table>
            <Pager total={candidates.data.total} skip={skip} limit={limit} onChange={setSkip} />
          </>
        )}
    </Section>
  );
}

export function HiringDrivePage() {
  const { jid = "" } = useParams();
  const { can } = useAuth();
  const navigate = useNavigate();
  const [editing, setEditing] = useState(false);
  const [resettingDrive, setResettingDrive] = useState(false);
  const [scheduling, setScheduling] = useState<ScheduleDefaults | null>(null);
  const [outcomeId, setOutcomeId] = useState<string | null>(null);
  const [deleteId, setDeleteId] = useState<string | null>(null);
  const [outcomeFilter, setOutcomeFilter] = useState<FinalOutcome | "">("");
  const path = TRACKER + "/drives/" + encodeURIComponent(jid);
  const drive = useQuery({ queryKey: ["interviews", "drive", jid], queryFn: () => api<DriveProfile>(path) });
  const report = useQuery({ queryKey: ["interviews", "drive-rounds", jid], queryFn: () => api<AttemptReport>(path + "/rounds") });
  if (drive.isLoading) return <Loading />;
  if (drive.error) return <ErrorNote error={drive.error} />;
  if (!drive.data) return null;
  const record = drive.data;
  const resetLabel = record.has_job ? "Reset drive" : "Clear interview history";
  const items = record.applications.filter((app) => !outcomeFilter || app.final_outcome === outcomeFilter);
  const outcomeApp = record.applications.find((app) => app.id === outcomeId);
  const deleteApp = record.applications.find((app) => app.id === deleteId);
  const totals = [
    { label: "Active applications", count: record.active_applications, outcome: "Pending" },
    { label: "Hired", count: record.hired, outcome: "Hired" },
    { label: "Not hired", count: record.not_hired, outcome: "Not hired" },
  ] as const;
  return (
    <>
      <Link to={TRACKER_PATH + "/drives"} className={linkStyle}>Hiring drives</Link>
      <div className="mt-3">
        <PageHeader title={record.company || record.job_id}
          sub={<div className="flex flex-wrap items-center gap-2">
            {record.company && <span>{record.job_id}</span>}
            {record.role && <span>{record.role}</span>}
            <TrackerStatus value={record.status} /><TrackerStatus value={record.hiring_outcome} />
          </div>}
          actions={(record.has_job && can("editor") || can("admin")) && (
            <>
              {record.has_job && can("editor") && <Button type="button" onClick={() => setEditing(true)}>Edit drive</Button>}
              {record.has_job && can("editor") && record.status === "Active" && (
                <Button type="button" variant="primary" onClick={() => setScheduling({ jobId: record.job_id })}>Schedule interviews</Button>
              )}
              {can("admin") && <Button type="button" variant="ghost" className="text-bad" onClick={() => setResettingDrive(true)}>{resetLabel}</Button>}
            </>
          )} />
      </div>
      <Panel className="mb-6 grid grid-cols-2 gap-4 p-4 md:grid-cols-4">
        <Figure label="Openings" value={record.openings ?? "—"}
          sub={record.remaining_openings === null ? undefined : record.remaining_openings + " remaining"} />
        {totals.map(({ label, count, outcome }) => (
          <button key={outcome} type="button" className="rounded text-left hover:bg-sunken" aria-pressed={outcomeFilter === outcome}
            onClick={() => setOutcomeFilter(outcomeFilter === outcome ? "" : outcome)}>
            <Figure label={label} value={count} />
          </button>
        ))}
      </Panel>
      <Section title={outcomeFilter === "Pending" ? "Active applications" : outcomeFilter || "Applications"}
        aside={outcomeFilter && <Button type="button" onClick={() => setOutcomeFilter("")}>Show all applications</Button>}>
        {!items.length ? <Empty title="No applications found" /> : (
          <Table head={["Student", "Round", "Current status", "Outcome", ...(can("editor") ? ["Actions"] : [])]}>
            {items.map((app) => <ApplicationRow key={app.id} app={app} actions={can("editor") ? (
              <>
                {canSchedule(app) && <Button type="button" variant="ghost" onClick={() => setScheduling(scheduleFor(app))}>Schedule</Button>}
                {app.final_outcome === "Pending" && <Button type="button" variant="ghost" onClick={() => setOutcomeId(app.id)}>Record outcome</Button>}
                <Button type="button" variant="ghost" className="text-bad" onClick={() => setDeleteId(app.id)}>Delete application</Button>
              </>
            ) : undefined} />)}
          </Table>
        )}
      </Section>
      {record.has_job && <JobCandidates key={record.job_id} jobId={record.job_id} />}
      {report.isLoading ? <Loading /> : report.error ? <ErrorNote error={report.error} /> : report.data && <InterviewReport data={report.data} allDates />}
      {editing && <DriveForm drive={record} onClose={() => setEditing(false)} />}
      {scheduling && <ScheduleDialog defaults={scheduling} onClose={() => setScheduling(null)} />}
      {outcomeApp && <OutcomeDialog app={outcomeApp} onClose={() => setOutcomeId(null)} />}
      {deleteApp && <DeleteApplicationDialog app={deleteApp} onClose={() => setDeleteId(null)} />}
      {resettingDrive && (
        <DeleteRecordDialog title={resetLabel + " for " + record.job_id + "?"} label={resetLabel} pendingLabel="Clearing…"
          confirmation={record.job_id} path={path}
          description={record.has_job
            ? "This clears all interview applications, attempts, and outcomes for this drive, sets its status to Active, and clears the openings count. The saved job, runs, and candidate list are kept."
            : "This clears the archived drive's interview applications, attempts, and outcomes."}
          onClose={() => setResettingDrive(false)}
          onDeleted={() => {
            setResettingDrive(false);
            setOutcomeFilter("");
            if (!record.has_job) navigate(TRACKER_PATH + "/drives");
          }} />
      )}
    </>
  );
}

export function ActiveFunnelPage() {
  const { can } = useAuth();
  const [status, setStatus] = useState<ActiveStatus | "">("");
  const [unique, setUnique] = useState(false);
  const [scheduling, setScheduling] = useState<ScheduleDefaults | null>(null);
  const [outcomeId, setOutcomeId] = useState<string | null>(null);
  const [deleteId, setDeleteId] = useState<string | null>(null);
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const funnel = useQuery({ queryKey: ["interviews", "funnel"], queryFn: () => api<Funnel>(TRACKER + "/funnel") });
  const items = funnel.data?.items.filter((app) => !status || app.current_status === status) ?? [];
  const outcomeApp = funnel.data?.items.find((app) => app.id === outcomeId);
  const deleteApp = funnel.data?.items.find((app) => app.id === deleteId);
  const uniqueRows = new Map<string, { student: TrackerStudent; count: number }>();
  if (unique) {
    for (const app of items) {
      const row = uniqueRows.get(app.student_id);
      if (row) row.count++;
      else uniqueRows.set(app.student_id, { student: app, count: 1 });
    }
  }
  return (
    <>
      <PageHeader title="Active Funnel" />
      {funnel.isLoading ? <Loading /> : funnel.error ? <ErrorNote error={funnel.error} /> : funnel.data && (
        <>
          <div className="mb-4 grid gap-3 sm:grid-cols-2">
            <Panel><button type="button" className="w-full rounded-lg p-4 text-left hover:bg-sunken" aria-pressed={!unique && !status}
              onClick={() => { setUnique(false); setStatus(""); }}><Figure label="Active applications" value={funnel.data.active_applications} /></button></Panel>
            <Panel><button type="button" className="w-full rounded-lg p-4 text-left hover:bg-sunken" aria-pressed={unique}
              onClick={() => { setUnique(true); setStatus(""); }}><Figure label="Unique active students" value={funnel.data.unique_students} /></button></Panel>
          </div>
          <div className="mb-6 flex flex-wrap gap-2">
            {ACTIVE_STATUSES.map((value) => (
              <Button key={value} type="button" variant={status === value ? "primary" : "secondary"} aria-pressed={status === value}
                onClick={() => { setStatus(status === value ? "" : value); setUnique(false); }}>
                {value} <span className="num">{funnel.data.statuses[value] ?? 0}</span>
              </Button>
            ))}
          </div>
          <Section title={unique ? "Unique active students" : status || "Active applications"}>
            {!items.length ? <Empty title="No active applications found" /> : unique ? (
              <Table head={["Student", <Th num>Active applications</Th>]}>
                {[...uniqueRows.values()].map(({ student, count }) => (
                  <tr key={student.student_id}><Td><StudentLink student={student} /></Td><Td num>{count}</Td></tr>
                ))}
              </Table>
            ) : (
              <Table head={["Student", "Drive", "Round", "Current status", "Actions"]}>
                {items.map((app) => <ApplicationRow key={app.id} app={app} activeOnly showDrive actions={
                  <>
                    {app.current_attempt && <Button type="button" variant="ghost" onClick={() => setAttempt(app.current_attempt)}>{can("editor") ? "Update interview" : "View interview"}</Button>}
                    {can("editor") && canSchedule(app) && <Button type="button" variant="ghost" onClick={() => setScheduling(scheduleFor(app))}>Schedule</Button>}
                    {can("editor") && <Button type="button" variant="ghost" onClick={() => setOutcomeId(app.id)}>Record outcome</Button>}
                    {can("editor") && <Button type="button" variant="ghost" className="text-bad" onClick={() => setDeleteId(app.id)}>Delete application</Button>}
                  </>
                } />)}
              </Table>
            )}
          </Section>
        </>
      )}
      {scheduling && <ScheduleDialog defaults={scheduling} onClose={() => setScheduling(null)} />}
      {outcomeApp && <OutcomeDialog app={outcomeApp} onClose={() => setOutcomeId(null)} />}
      {deleteApp && <DeleteApplicationDialog app={deleteApp} onClose={() => setDeleteId(null)} />}
      {attempt && <AttemptDialog attempt={attempt} onClose={() => setAttempt(null)} />}
    </>
  );
}
