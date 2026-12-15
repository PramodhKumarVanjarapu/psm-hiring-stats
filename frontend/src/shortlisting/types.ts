export const BASE = "/api/v1/resume-shortlists";
export interface ToolConfig {
  github_available: boolean; git_available: boolean; gemini_available: boolean; placement_available: boolean;
  gemini_model: string; gemini_review_model: string; placement_sheet: string; service_account_email: string;
  ocr_available: boolean; flashtext_available: boolean; shared_cache_available: boolean; max_candidates: number;
}
export interface ToolOptions {
  title: string; job_id: string | null; source_id: string | null; text: string;
  input_type: "resumes" | "github" | "results"; columns: Record<string, string>;
  analyse_resumes: boolean; github: boolean; rank: boolean; placement: boolean; placement_sheet: string;
  job_description: string; must_have: string; good_to_have: string; top_n: number;
  weights: Record<string, number>; count_github: boolean; advanced_ranking: boolean;
  priority_weights: Record<string, number>; technology_threshold: number; min_matching_projects: number;
  workers: number; engine: "regex" | "flashtext"; extra_technologies: string; run_tech: boolean;
  run_projects: boolean; include_raw: boolean; reuse_progress: boolean; use_gemini: boolean;
  gemini_max_calls: number; scan_method: "api" | "hybrid" | "clone"; github_parallel_requests: number;
  skip_forks: boolean; all_profiles: boolean; max_repos: number; initial_repo_budget: number;
  exhaustive_github: boolean; relevance_requirements: string; blocked_accounts: string;
}
export const defaults: ToolOptions = {
  title: "", job_id: null, source_id: null, text: "", input_type: "resumes", columns: {},
  analyse_resumes: true, github: false, rank: true, placement: false, placement_sheet: "",
  job_description: "", must_have: "", good_to_have: "", top_n: 20,
  weights: { experience: 35, projects: 35, github: 20, certifications: 0, listed: 10 }, count_github: true,
  advanced_ranking: false, priority_weights: { github: 50, project: 30, experience: 20 }, technology_threshold: 60,
  min_matching_projects: 2, workers: 4, engine: "regex", extra_technologies: "", run_tech: true,
  run_projects: true, include_raw: false, reuse_progress: true, use_gemini: false, gemini_max_calls: 500,
  scan_method: "api", github_parallel_requests: 20, skip_forks: true, all_profiles: false, max_repos: 100,
  initial_repo_budget: 15, exhaustive_github: false, relevance_requirements: "", blocked_accounts: "",
};
export interface Shortlist {
  id: string; title: string; job_id: string | null; status: "queued" | "running" | "done" | "failed";
  message: string; total: number; completed: number; succeeded: number; failed: number; reused: number;
  top_n: number; must: string[][]; good: string[][]; github: boolean; duplicates: number;
  created_at: string; updated_at: string; options: Partial<ToolOptions>; warnings?: string[];
  review_status?: string; review_message?: string; review_completed?: number; review_wanted?: number;
}
export interface DataRow { row_id: string; phone: string; name?: string; [key: string]: unknown }
export interface FilterSpec {
  id: number; column: string; logic: string; values: string[]; match: string; combine: string;
  low: number | null; high: number | null; phone_mode: boolean; technology_aliases: boolean;
}
export interface ResultQuery {
  filters: Omit<FilterSpec, "id">[]; combine: "AND" | "OR"; search: string; top_only: boolean;
  reviewed_only: boolean; sort: string; columns: string[]; include_diagnostics: boolean;
  include_raw: boolean; excel_phone: boolean; limit: number; skip: number;
}
export interface QueryResults {
  total: number; items: DataRow[]; columns: string[]; available_columns: string[];
  ignored: string[]; notes: string[]; per_filter: { description: string; matched: number }[];
}
export interface ApplyPreview {
  ready: number; errors: number; preview_token: string;
  items: { identity: string; name: string | null; previous: string | null; value: string | null; outcome: string; message: string }[];
}
export const area = "w-full rounded-md border border-line bg-surface px-3 py-2 text-sm focus:border-primary focus:outline-none";
export const labels: Record<string, string> = {
  rank: "Skill rank", final_rank: "Gemini rank", priority_rank: "Priority rank", name: "Name", phone: "Mobile",
  score: "Evidence score", must_have_matched: "Must-have match", priority: "Evidence priority",
  in_experience: "Work evidence", in_projects: "Project evidence", in_github: "GitHub evidence",
  only_listed: "Listed only", missing_skills: "Missing skills", good_to_have: "Optional skills",
  competency_levels: "Competency levels", tr_status: "TR status", bucket: "Bucket", coding_score: "Coding score",
  resume_link: "Resume", github_profile: "GitHub", gemini_fit: "Gemini fit", gemini_reason: "Gemini reason",
};
export const cell = (value: unknown): string => value === null || value === undefined ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);
export const numeric = (value: unknown): number => cell(value).trim() && Number.isFinite(Number(value)) ? Number(value) : Infinity;
