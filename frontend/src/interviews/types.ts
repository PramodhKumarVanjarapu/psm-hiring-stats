export const TRACKER = "/api/v1/interviews";
export const TRACKER_PATH = "/interviews";

export const INTERVIEW_ROUNDS = ["TR1", "TR2", "MR"] as const;
export const ATTENDANCE = ["Scheduled", "Attended", "No-show", "Postponed", "Cancelled"] as const;
export const DISPLAY_ATTENDANCE = [...ATTENDANCE, "Attendance unrecorded"] as const;
export const RESULTS = ["Result pending", "Selected for next round", "On hold", "Rejected"] as const;
export const ACTIVE_STATUSES = [
  "Awaiting scheduling", "Scheduled", "Awaiting results", "On hold", "Awaiting follow-up", "Awaiting rescheduling",
] as const;

export type Attendance = typeof ATTENDANCE[number];
export type DisplayAttendance = typeof DISPLAY_ATTENDANCE[number];
export type Result = typeof RESULTS[number];
export type ActiveStatus = typeof ACTIVE_STATUSES[number];
export type FinalOutcome = "Pending" | "Hired" | "Not hired";
export type DriveStatus = "Active" | "Closed";

export interface TrackerStudent {
  student_id: string;
  name: string;
  product: string;
}

export interface JobCandidate extends TrackerStudent {
  schedulable_rounds: string[];
}

export interface Drive {
  job_id: string;
  company: string | null;
  role: string | null;
  openings: number | null;
  status: DriveStatus;
  has_job: boolean;
  active_applications: number;
  hired: number;
  not_hired: number;
  remaining_openings: number | null;
  hiring_outcome: string;
}

interface Attribution {
  by: string;
  at: string;
}

export interface Application {
  id: string;
  student_id: string;
  name: string;
  product: string;
  job_id: string;
  company: string | null;
  role: string | null;
  drive_status: DriveStatus;
  current_round: string | null;
  current_status: ActiveStatus | FinalOutcome;
  schedulable_rounds: string[];
  final_outcome: FinalOutcome;
  revision: number;
  current_attempt: Attempt | null;
  decision: (Attribution & { outcome: FinalOutcome; note: string | null }) | null;
}

export interface Attempt {
  id: string;
  application_id: string;
  round: string;
  scheduled_date: string;
  attendance: Attendance;
  display_attendance: DisplayAttendance;
  result: Result | null;
  next_round: string | null;
  feedback: string | null;
  rejection_reason: string | null;
  is_current: boolean;
}

export interface AttemptDetail extends Attempt {
  revision: number;
  next_round_options: string[];
  audit: (Attribution & { changes: Record<string, { from: string | null; to: string | null }> })[];
}

export interface ReportAttempt extends Attempt, TrackerStudent {
  job_id: string;
  company: string | null;
  role: string | null;
}

export interface Counts {
  attempts: number;
  unique_students: number;
  attendance: Record<DisplayAttendance, number>;
  results: Record<Result, number>;
}

export interface AttemptReport {
  items: ReportAttempt[];
  totals: Counts;
  groups: (Counts & Pick<ReportAttempt, "job_id" | "company" | "round">)[];
  options: Record<"company" | "role" | "round" | "product", string[]>;
}

export interface StudentProfile extends TrackerStudent {
  applications: (Application & { attempts: Attempt[] })[];
}

export interface DriveProfile extends Drive {
  applications: Application[];
}

export interface Funnel {
  items: Application[];
  active_applications: number;
  unique_students: number;
  statuses: Partial<Record<ActiveStatus, number>>;
}

export function todayIST() {
  const parts = new Intl.DateTimeFormat("en", {
    timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(new Date());
  return ["year", "month", "day"].map((type) => parts.find((part) => part.type === type)?.value).join("-");
}

export function auditTime(at: string) {
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short",
  }).format(new Date(at)) + " IST";
}
