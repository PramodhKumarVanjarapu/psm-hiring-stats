import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link, NavLink, Outlet } from "react-router-dom";
import { api } from "../api";
import { Td, cx } from "../components/ui";
import type { Paged } from "../types";
import { TRACKER, TRACKER_PATH, type Application, type JobCandidate, type TrackerStudent } from "./types";

const sections = [
  { id: "", label: "Daily Interviews" },
  { id: "/students", label: "Student Profiles" },
  { id: "/funnel", label: "Active Funnel" },
  { id: "/drives", label: "Hiring Drives" },
];

export function TrackerLayout() {
  return (
    <>
      <nav aria-label="Interview tracker" className="mb-5 grid grid-cols-2 gap-x-1 border-b border-line sm:flex">
        {sections.map(({ id, label }) => (
          <NavLink key={id} to={TRACKER_PATH + id} end={!id} className={({ isActive }) => cx(
            "whitespace-nowrap border-b-2 px-3 py-2 text-sm font-medium",
            isActive ? "border-primary text-ink" : "border-transparent text-muted hover:text-ink",
          )}>{label}</NavLink>
        ))}
      </nav>
      <Outlet />
    </>
  );
}

export function useRefreshTracker() {
  const client = useQueryClient();
  return () => client.invalidateQueries({ queryKey: ["interviews"] });
}

export function useDriveCandidates(jobId: string, q: string, limit: number, skip: number) {
  return useQuery({
    queryKey: ["interviews", "drive-candidates", jobId, q, limit, skip],
    queryFn: () => api<Paged<JobCandidate>>(TRACKER + "/drives/" + encodeURIComponent(jobId) + "/candidates", {
      query: { q, limit, skip },
    }),
    enabled: !!jobId,
  });
}

export function StudentLink({ student }: { student: TrackerStudent }) {
  return (
    <>
      <Link className="font-medium text-primary hover:underline" to={TRACKER_PATH + "/students/" + encodeURIComponent(student.student_id)}>
        {student.name}
      </Link>
      <div className="text-xs text-muted">{student.student_id} · {student.product}</div>
    </>
  );
}

export function DriveLink({ jobId, company, role }: { jobId: string; company: string | null; role?: string | null }) {
  const details = [company && jobId, role].filter(Boolean).join(" · ");
  return (
    <>
      <Link className="font-medium text-primary hover:underline" to={TRACKER_PATH + "/drives/" + encodeURIComponent(jobId)}>
        {company || jobId}
      </Link>
      {details && <div className="text-xs text-muted">{details}</div>}
    </>
  );
}

export function TrackerStatus({ value }: { value: string }) {
  const tone = ["Attended", "Selected for next round", "Hired", "Active", "Hires confirmed"].includes(value)
    ? "bg-good-bg text-good"
    : ["Rejected", "Not hired", "No-show", "Cancelled", "Closed without a hire"].includes(value)
      ? "bg-bad-bg text-bad"
      : ["Attendance unrecorded", "Awaiting results", "Awaiting follow-up", "On hold", "Postponed", "Result pending"].includes(value)
        ? "bg-warn-bg text-warn"
        : "bg-sunken text-ink";
  return <span className={cx("inline-block whitespace-nowrap rounded px-2 py-0.5 text-xs font-medium", tone)}>{value}</span>;
}

export function ApplicationRow({ app, showDrive, activeOnly, actions }: {
  app: Application; showDrive?: boolean; activeOnly?: boolean; actions?: ReactNode;
}) {
  return (
    <tr>
      <Td><StudentLink student={app} /></Td>
      {showDrive && <Td><DriveLink jobId={app.job_id} company={app.company} role={app.role} /></Td>}
      <Td>{app.current_round ?? "—"}</Td>
      <Td><TrackerStatus value={app.current_status} /></Td>
      {!activeOnly && <Td><TrackerStatus value={app.final_outcome} /></Td>}
      {actions !== undefined && <Td className="whitespace-nowrap">{actions}</Td>}
    </tr>
  );
}
