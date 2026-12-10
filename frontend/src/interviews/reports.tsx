import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { Button, Empty, ErrorNote, Field, Input, Loading, PageHeader, Pager, Panel, Section, Select, Table, Td, Th, cx } from "../components/ui";
import { DriveLink, StudentLink, TrackerStatus, useRoundOptions } from "./common";
import { AttemptDialog, ScheduleDialog } from "./dialogs";
import {
  DISPLAY_ATTENDANCE, NEXT_ROUND_RESULT, RESULTS, TRACKER, resultLabel, roundLabel, todayIST,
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
          <Td>{attempt.round_label ?? attempt.round}</Td>
          <AttemptStatusCells attempt={attempt} />
          <Td>{attempt.next_round_label ?? attempt.next_round ?? "—"}</Td>
          <Td>
            <Button type="button" variant="ghost" onClick={() => onOpen(attempt)}
              aria-label={(can("editor") ? "Update " : "View ") + (attempt.round_label ?? attempt.round) + " on " + attempt.scheduled_date}>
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
      <Td>{attempt.result ? <TrackerStatus value={resultLabel(attempt.result)} /> : "—"}</Td>
    </>
  );
}

function ReportTable({ items, onOpen }: { items: ReportAttempt[]; onOpen: (a: Attempt) => void }) {
  const { can } = useAuth();
  const action = can("editor") ? "Update" : "View";
  const button = (attempt: ReportAttempt) => (
    <Button type="button" variant="ghost" onClick={() => onOpen(attempt)}
      aria-label={action + " " + (attempt.round_label ?? attempt.round) + " interview for " + attempt.name}>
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
              <span className="text-xs text-muted">{attempt.round_label ?? attempt.round}</span>
              <TrackerStatus value={attempt.display_attendance} />
              {attempt.result && <TrackerStatus value={resultLabel(attempt.result)} />}
            </div>
          </li>
        ))}
      </ul>
      <Table className="hidden sm:block"
        head={["Student", "Drive", "Round", "Attendance", "Result", "Details"]}>
        {items.map((attempt) => (
          <tr key={attempt.id}>
            <Td><StudentLink student={attempt} /></Td>
            <Td><DriveLink jobId={attempt.job_id} company={attempt.company} role={attempt.role} /></Td>
            <Td>{attempt.round_label ?? attempt.round}</Td>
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

function CountLink({ count, label, onClick }: { count: number; label: string; onClick?: () => void }) {
  if (!count) return <span className="text-muted">0</span>;
  if (!onClick) return <>{count}</>;
  return <button type="button" className="font-medium text-primary underline-offset-2 hover:underline" aria-label={label} onClick={onClick}>{count}</button>;
}

export function RoundSummary({ groups, onOpen }: { groups: AttemptReport["groups"]; onOpen?: (drill: Drilldown) => void }) {
  if (!groups.length) return null;
  return (
    <Section title="Results by Job ID and round">
      <Table head={["Drive", "Round", ...["Students", ...RESULTS].map((label) => <Th key={label} num>{label}</Th>)]}>
        {groups.map((group) => {
          const roundName = group.round_label ?? group.round;
          const caption = group.job_id + " · " + roundName;
          const filter = { jobId: group.job_id, round: group.round };
          return (
            <tr key={JSON.stringify([group.job_id, group.round])}>
              <Td><DriveLink jobId={group.job_id} company={group.company} /></Td>
              <Td>{roundName}</Td>
              <Td num><CountLink count={group.unique_students} label={"Students for " + caption}
                onClick={onOpen && (() => onOpen({ ...filter, label: caption + " · Unique students", unique: true }))} /></Td>
              {RESULTS.map((result) => (
                <Td key={result} num>
                  <CountLink count={group.results[result] + (result === "Selected" ? group.results[NEXT_ROUND_RESULT] : 0)}
                    label={result + " for " + caption}
                    onClick={onOpen && (() => onOpen({ ...filter, label: caption + " · " + result, result }))} />
                </Td>
              ))}
            </tr>
          );
        })}
      </Table>
    </Section>
  );
}

function uniqueStudentRows(items: ReportAttempt[]) {
  const students = new Map<string, { record: ReportAttempt; attempts: number }>();
  for (const item of items) {
    const existing = students.get(item.student_id);
    if (existing) existing.attempts++;
    else students.set(item.student_id, { record: item, attempts: 1 });
  }
  return [...students.values()].sort((a, b) => a.record.name.localeCompare(b.record.name));
}

function InterviewReport({ data }: { data: AttemptReport }) {
  const [drill, setDrill] = useState<Drilldown | null>(null);
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [skip, setSkip] = useState(0);
  const limit = 5;
  const records = useRef<HTMLDivElement>(null);
  const open = (next: Drilldown) => {
    setDrill(next);
    setSkip(0);
    records.current?.focus({ preventScroll: true });
    records.current?.scrollIntoView({ block: "start" });
  };
  const items = data.items.filter((row) => (
    (!drill?.jobId || drill.jobId === row.job_id) && (!drill?.round || drill.round === row.round) &&
    (!drill?.attendance || drill.attendance === row.display_attendance) &&
    (!drill?.result || (row.result && drill.result === resultLabel(row.result)))
  ));
  const studentRows = drill?.unique ? uniqueStudentRows(items) : [];
  const total = drill?.unique ? studentRows.length : items.length;
  const pageStart = Math.min(skip, Math.max(0, Math.floor((total - 1) / limit) * limit));
  const cards = [
    { label: "Interview attempts", count: data.totals.attempts },
    { label: "Unique students", count: data.totals.unique_students, unique: true },
    { label: "Result pending", count: data.totals.results["Result pending"], result: "Result pending" },
    { label: "Attendance unrecorded", count: data.totals.attendance["Attendance unrecorded"], attendance: "Attendance unrecorded" },
  ] satisfies (Drilldown & { count: number })[];
  return (
    <>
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
      <div className="mb-6 flex flex-wrap gap-2">
        {DISPLAY_ATTENDANCE.filter((label) => label !== "Attendance unrecorded").map((attendance) => (
          <Button key={attendance} type="button" disabled={!data.totals.attendance[attendance]} onClick={() => open({ label: attendance, attendance })}>
            {attendance} <span className="num">{data.totals.attendance[attendance]}</span>
          </Button>
        ))}
      </div>
      <RoundSummary groups={data.groups} onOpen={open} />
      <div ref={records} tabIndex={-1} className="scroll-mt-20" aria-label="Interview records">
        <Section title={drill?.label ?? "Interview attempts"}
          aside={drill && <Button type="button" onClick={() => { setDrill(null); setSkip(0); }}>Show all attempts</Button>}>
          {!total ? <Empty title="No interview attempts found" /> : drill?.unique ? (
            <Table head={["Student", <Th num>Interview attempts</Th>]}>
              {studentRows.slice(pageStart, pageStart + limit).map(({ record, attempts }) => (
                <tr key={record.student_id}><Td><StudentLink student={record} /></Td><Td num>{attempts}</Td></tr>
              ))}
            </Table>
          ) : <ReportTable items={items.slice(pageStart, pageStart + limit)} onOpen={setAttempt} />}
          <Pager total={total} skip={pageStart} limit={limit} onChange={setSkip} />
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
  const catalog = useRoundOptions();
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
                {[...choices].map((option) => (
                  <option key={option} value={option}>{field === "round" ? roundLabel(option, catalog.data) : option}</option>
                ))}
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
