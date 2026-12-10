import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { Button, Empty, ErrorNote, Field, Input, Loading, PageHeader, Panel, Section, Select, Table, Td, Th, cx } from "../components/ui";
import { DriveLink, StudentLink, TrackerStatus } from "./common";
import { AttemptDialog, ScheduleDialog } from "./dialogs";
import {
  DISPLAY_ATTENDANCE, RESULTS, TRACKER, todayIST,
  type Attempt, type AttemptReport, type DisplayAttendance, type ReportAttempt, type Result,
} from "./types";

export function AttemptTable({ attempts, onOpen }: { attempts: Attempt[]; onOpen: (attempt: Attempt) => void }) {
  const { can } = useAuth();
  if (!attempts.length) return <Empty title="No interview attempts found" />;
  return (
    <Table head={["Scheduled date (IST)", "Round", "Attendance", "Result", "Next round", "Details"]}>
      {attempts.map((attempt) => (
        <tr key={attempt.id}>
          <Td className="num whitespace-nowrap">{attempt.scheduled_date}</Td>
          <Td>{attempt.round}</Td>
          <AttemptStatusCells attempt={attempt} />
          <Td>
            <Button type="button" variant="ghost" onClick={() => onOpen(attempt)}
              aria-label={(can("editor") ? "Update " : "View ") + attempt.round + " on " + attempt.scheduled_date}>
              {can("editor") ? "Update" : "View"}
            </Button>
          </Td>
        </tr>
      ))}
    </Table>
  );
}

function AttemptStatusCells({ attempt }: { attempt: Attempt }) {
  return (
    <>
      <Td><TrackerStatus value={attempt.display_attendance} /></Td>
      <Td>{attempt.result ? <TrackerStatus value={attempt.result} /> : "—"}</Td>
      <Td>{attempt.next_round ?? "—"}</Td>
    </>
  );
}

function ReportTable({ items, showDate, onOpen }: { items: ReportAttempt[]; showDate: boolean; onOpen: (a: Attempt) => void }) {
  const { can } = useAuth();
  const action = can("editor") ? "Update" : "View";
  const button = (attempt: ReportAttempt) => (
    <Button type="button" variant="ghost" onClick={() => onOpen(attempt)}
      aria-label={action + " " + attempt.round + " interview for " + attempt.name}>
      {action}
    </Button>
  );
  return (
    <>
      <ul className="grid gap-2 sm:hidden">
        {items.map((attempt) => (
          <li key={attempt.id} className="rounded-lg border border-line bg-surface p-3">
            <div className="flex items-start justify-between gap-2">
              <div><StudentLink student={attempt} /></div>
              {button(attempt)}
            </div>
            <div className="mt-2"><DriveLink jobId={attempt.job_id} company={attempt.company} role={attempt.role} /></div>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <span className="text-xs text-muted">{attempt.round}{showDate && " · " + attempt.scheduled_date}</span>
              <TrackerStatus value={attempt.display_attendance} />
              {attempt.result && <TrackerStatus value={attempt.result} />}
              {attempt.next_round && <span className="text-xs text-muted">Next round · {attempt.next_round}</span>}
            </div>
          </li>
        ))}
      </ul>
      <Table className="hidden sm:block"
        head={["Student", "Drive", ...(showDate ? ["Scheduled date (IST)"] : []), "Round", "Attendance", "Result", "Next round", "Details"]}>
        {items.map((attempt) => (
          <tr key={attempt.id}>
            <Td><StudentLink student={attempt} /></Td>
            <Td><DriveLink jobId={attempt.job_id} company={attempt.company} role={attempt.role} /></Td>
            {showDate && <Td className="num whitespace-nowrap">{attempt.scheduled_date}</Td>}
            <Td>{attempt.round}</Td>
            <AttemptStatusCells attempt={attempt} />
            <Td>{button(attempt)}</Td>
          </tr>
        ))}
      </Table>
    </>
  );
}

type Drilldown = {
  label: string;
  jobId?: string;
  round?: string;
  attendance?: DisplayAttendance;
  result?: Result;
  unique?: boolean;
};

function CountLink({ count, label, onClick }: { count: number; label: string; onClick: () => void }) {
  if (!count) return <span className="text-muted">0</span>;
  return <button type="button" className="font-medium text-primary underline-offset-2 hover:underline" aria-label={label} onClick={onClick}>{count}</button>;
}

function UniqueStudents({ items }: { items: ReportAttempt[] }) {
  const students = new Map<string, { record: ReportAttempt; attempts: number }>();
  for (const item of items) {
    const existing = students.get(item.student_id);
    if (existing) existing.attempts++;
    else students.set(item.student_id, { record: item, attempts: 1 });
  }
  return (
    <Table head={["Student", <Th num>Interview attempts</Th>]}>
      {[...students.values()].sort((a, b) => a.record.name.localeCompare(b.record.name)).map(({ record, attempts }) => (
        <tr key={record.student_id}><Td><StudentLink student={record} /></Td><Td num>{attempts}</Td></tr>
      ))}
    </Table>
  );
}

export function InterviewReport({ data, allDates = false }: { data: AttemptReport; allDates?: boolean }) {
  const [drill, setDrill] = useState<Drilldown | null>(null);
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const records = useRef<HTMLDivElement>(null);
  const open = (next: Drilldown) => {
    setDrill(next);
    records.current?.focus({ preventScroll: true });
    records.current?.scrollIntoView({ block: "start" });
  };
  const items = data.items.filter((row) => (
    (!drill?.jobId || drill.jobId === row.job_id) && (!drill?.round || drill.round === row.round) &&
    (!drill?.attendance || drill.attendance === row.display_attendance) && (!drill?.result || drill.result === row.result)
  ));
  const cards = [
    { label: "Interview attempts", count: data.totals.attempts },
    { label: "Unique students", count: data.totals.unique_students, unique: true },
    { label: "Result pending", count: data.totals.results["Result pending"], result: "Result pending" },
    { label: "Attendance unrecorded", count: data.totals.attendance["Attendance unrecorded"], attendance: "Attendance unrecorded" },
  ] satisfies (Drilldown & { count: number })[];
  return (
    <>
      {!allDates && (
        <div className="mb-5 grid grid-cols-2 gap-3 md:grid-cols-4">
          {cards.map(({ count, ...filter }) => (
            <Panel key={filter.label}>
              <button type="button" onClick={() => open(filter)} disabled={!count}
                className={cx("block w-full rounded-lg px-4 py-3 text-left", count > 0 && "hover:bg-sunken")}>
                <span className="block text-sm text-muted">{filter.label}</span>
                <span className="num block text-2xl font-semibold">{count}</span>
              </button>
            </Panel>
          ))}
        </div>
      )}
      {!allDates && (
        <div className="mb-6 flex flex-wrap gap-2">
          {DISPLAY_ATTENDANCE.filter((label) => label !== "Attendance unrecorded").map((attendance) => (
            <Button key={attendance} type="button" disabled={!data.totals.attendance[attendance]} onClick={() => open({ label: attendance, attendance })}>
              {attendance} <span className="num">{data.totals.attendance[attendance]}</span>
            </Button>
          ))}
        </div>
      )}
      {data.groups.length > 0 && (
        <Section title="Results by Job ID and round">
          <Table head={["Drive", "Round", ...["Attempts", "Students", ...RESULTS].map((label) => <Th key={label} num>{label}</Th>)]}>
            {data.groups.map((group) => {
              const caption = group.job_id + " · " + group.round;
              const filter = { jobId: group.job_id, round: group.round };
              return (
                <tr key={JSON.stringify([group.job_id, group.round])}>
                  <Td><DriveLink jobId={group.job_id} company={group.company} /></Td>
                  <Td>{group.round}</Td>
                  <Td num><CountLink count={group.attempts} label={"Attempts for " + caption} onClick={() => open({ ...filter, label: caption })} /></Td>
                  <Td num><CountLink count={group.unique_students} label={"Students for " + caption} onClick={() => open({ ...filter, label: caption + " · Unique students", unique: true })} /></Td>
                  {RESULTS.map((result) => (
                    <Td key={result} num><CountLink count={group.results[result]} label={result + " for " + caption}
                      onClick={() => open({ ...filter, label: caption + " · " + result, result })} /></Td>
                  ))}
                </tr>
              );
            })}
          </Table>
        </Section>
      )}
      <div ref={records} tabIndex={-1} className="scroll-mt-20" aria-label="Interview records">
        <Section title={drill?.label ?? "Interview attempts"} aside={drill && <Button type="button" onClick={() => setDrill(null)}>Show all attempts</Button>}>
          {!items.length ? <Empty title="No interview attempts found" /> : drill?.unique ?
            <UniqueStudents items={items} /> : <ReportTable items={items} onOpen={setAttempt} showDate={allDates} />}
        </Section>
      </div>
      {attempt && <AttemptDialog attempt={attempt} onClose={() => setAttempt(null)} />}
    </>
  );
}

const dailyFields = { company: "Company", role: "Role", round: "Round", product: "Product" } as const;
const noFilters = { company: "", role: "", round: "", product: "" };

export function DailyInterviewsPage() {
  const { can } = useAuth();
  const [date, setDate] = useState(todayIST);
  const [filters, setFilters] = useState(noFilters);
  const [scheduling, setScheduling] = useState(false);
  const report = useQuery({
    queryKey: ["interviews", "daily", date, filters],
    queryFn: () => api<AttemptReport>(TRACKER + "/daily", { query: { ...filters, scheduled_date: date } }),
  });
  return (
    <>
      <PageHeader title="Daily Interviews" sub="Review scheduled interviews, attendance and results by date in India Standard Time."
        actions={can("editor") && <Button type="button" variant="primary" onClick={() => setScheduling(true)}>Schedule interviews</Button>} />
      <div className="mb-5 grid grid-cols-2 gap-3 lg:grid-cols-5">
        <Field label="Date (IST)" className="col-span-2 lg:col-span-1">
          <Input type="date" value={date} onChange={(event) => { setDate(event.target.value); setFilters(noFilters); }} />
        </Field>
        {(Object.keys(dailyFields) as (keyof typeof dailyFields)[]).map((field) => {
          const choices = new Set(report.data?.options[field] ?? []);
          if (filters[field]) choices.add(filters[field]);
          return (
            <Field label={dailyFields[field]} key={field}>
              <Select value={filters[field]} onChange={(event) => setFilters({ ...filters, [field]: event.target.value })}>
                <option value="">All</option>
                {[...choices].map((option) => <option key={option}>{option}</option>)}
              </Select>
            </Field>
          );
        })}
      </div>
      {report.isLoading ? <Loading /> : report.error ? <ErrorNote error={report.error} /> : report.data &&
        <InterviewReport key={JSON.stringify([date, filters])} data={report.data} />}
      {scheduling && <ScheduleDialog defaults={{ date: date || todayIST() }} onClose={() => setScheduling(false)}
        onScheduled={(scheduledDate) => { setDate(scheduledDate); setFilters(noFilters); }} />}
    </>
  );
}
