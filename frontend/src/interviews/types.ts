export const TRACKER = "/api/v1/interviews";
export const TRACKER_PATH = "/interviews";

export const ATTENDANCE = ["Scheduled", "Attended", "No-show", "Postponed", "Cancelled"] as const;
export const DISPLAY_ATTENDANCE = [...ATTENDANCE, "Attendance unrecorded"] as const;
export const RESULTS = ["Result pending", "Selected", "On hold", "Rejected"] as const;
export const NEXT_ROUND_RESULT = "Selected for next round";
export const ACTIVE_STATUSES = [
  "Awaiting scheduling", "Scheduled", "Awaiting results", "On hold", "Awaiting follow-up", "Awaiting rescheduling",
] as const;

export type Attendance = typeof ATTENDANCE[number];
export type DisplayAttendance = typeof DISPLAY_ATTENDANCE[number];
export type Result = typeof RESULTS[number];
type AttemptResult = Result | typeof NEXT_ROUND_RESULT;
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

export interface RoundOption {
  id: string;
  label: string;
}

export interface Drive {
  job_id: string;
  company: string | null;
  role: string | null;
  openings: number | null;
  status: DriveStatus;
  has_job: boolean;
  rounds: string[];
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
  current_round_label: string | null;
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
  round_label: string;
  scheduled_date: string;
  attendance: Attendance;
  display_attendance: DisplayAttendance;
  result: AttemptResult | null;
  next_round: string | null;
  next_round_label: string | null;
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
  results: Record<AttemptResult, number>;
}

export interface AttemptReport {
  items: ReportAttempt[];
  totals: Counts;
  groups: (Counts & Pick<ReportAttempt, "job_id" | "company" | "round" | "round_label">)[];
  options: Record<"company" | "role" | "round" | "product", string[]>;
}

export interface StudentProfile extends TrackerStudent {
  applications: (Application & {
    attempts: Attempt[];
    outcome_history: (Attribution & { from: FinalOutcome; outcome: FinalOutcome; note: string | null })[];
  })[];
}

export interface DriveApplication extends Application {
  mobile: string | null;
  rounds: Record<string, Attempt>;
}

export interface DriveProfile extends Drive {
  applications: DriveApplication[];
}

export interface Funnel {
  items: Application[];
  active_applications: number;
  unique_students: number;
  statuses: Partial<Record<ActiveStatus, number>>;
}

export function resultLabel(result: AttemptResult): Result {
  return result === NEXT_ROUND_RESULT ? "Selected" : result;
}

export function todayIST() {
  const parts = new Intl.DateTimeFormat("en", {
    timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(new Date());
  return ["year", "month", "day"].map((type) => parts.find((part) => part.type === type)?.value).join("-");
}

export function roundLabel(id: string, options?: RoundOption[]) {
  return options?.find((option) => option.id === id)?.label ?? id;
}

export function auditTime(at: string) {
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short",
  }).format(new Date(at)) + " IST";
}
