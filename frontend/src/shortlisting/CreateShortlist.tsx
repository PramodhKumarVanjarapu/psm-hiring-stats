import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { Button, ErrorNote, Field, Input, Note, Panel, Select, Table, Td } from "../components/ui";
import { area, BASE, cell, defaults, type DataRow, type Shortlist, type ToolConfig, type ToolOptions } from "./types";

export function CreateShortlist({ job, source }: { job: string; source: string }) {
  const navigate = useNavigate();
  const [options, setOptions] = useState<ToolOptions>(() => ({ ...defaults, job_id: job || null, source_id: source || null,
    ...(source ? { analyse_resumes: false, input_type: "results" as const } : {}) }));
  const [fileColumns, setFileColumns] = useState<string[]>([]);
  const config = useQuery({ queryKey: ["shortlist-config"], queryFn: () => api<ToolConfig>(BASE + "/config") });
  const sourceRun = useQuery({ queryKey: ["shortlist", source], queryFn: () => api<Shortlist>(`${BASE}/${source}`), enabled: !!source });
  const preview = useMutation({ mutationFn: () => api<{ candidates: DataRow[]; duplicates: number; columns: string[] }>(BASE + "/preview", { method: "POST", body: options }) });
  const upload = useMutation({
    mutationFn: (file: File) => { const form = new FormData(); form.set("file", file); return api<{ text: string; columns: string[]; rows: number }>(BASE + "/import", { method: "POST", form }); },
    onSuccess: (data) => { setOptions((old) => ({ ...old, text: data.text, columns: {} })); setFileColumns(data.columns); preview.reset(); },
  });
  const skills = useMutation({
    mutationFn: () => api<{ must_have: string; good_to_have: string }>(BASE + "/skills", { method: "POST", body: { job_description: options.job_description } }),
    onSuccess: (data) => setOptions((old) => ({ ...old, ...data })),
  });
  const create = useMutation({ mutationFn: () => api<Shortlist>(BASE, { method: "POST", body: options }),
    onSuccess: (data) => navigate(`/resume-shortlisting/${data.id}`) });
  function set<K extends keyof ToolOptions>(key: K, value: ToolOptions[K]) { setOptions((old) => ({ ...old, [key]: value })); preview.reset(); create.reset(); }
  function toggleStep(key: "analyse_resumes" | "github" | "rank" | "placement", value: boolean) {
    setOptions((old) => { const next = { ...old, [key]: value }; next.input_type = next.analyse_resumes ? "resumes" : next.github && next.input_type !== "results" ? "github" : "results"; return next; });
    preview.reset();
  }
  const numberField = (key: keyof ToolOptions, label: string, min: number, max: number) => <Field label={label}><Input type="number" min={min} max={max} required value={String(options[key])} onChange={(e) => set(key, Number(e.target.value) as never)} /></Field>;
  const checkbox = (key: keyof ToolOptions, label: string, disabled = false) => <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!!options[key]} disabled={disabled} onChange={(e) => set(key, e.target.checked as never)} />{label}</label>;
  const weights = (key: "weights" | "priority_weights", names: Record<string, string>) => <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-5">{Object.entries(names).map(([name, label]) => <Field key={name} label={label}><Input type="number" min={0} max={1000} value={options[key][name]} onChange={(e) => set(key, { ...options[key], [name]: Number(e.target.value) })} /></Field>)}</div>;
  const hasStep = options.analyse_resumes || options.github || options.rank || options.placement;
  return <form className="space-y-5" onSubmit={(event) => { event.preventDefault(); if (!create.isPending) create.mutate(); }}>
    <Panel className="space-y-4 p-5">
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Shortlist name"><Input value={options.title} maxLength={200} placeholder="e.g. Backend developer · December" onChange={(e) => set("title", e.target.value)} /></Field>
        <Field label="Job ID (optional)" hint="Link a job to review and update its RS stage."><Input value={options.job_id || ""} maxLength={100} onChange={(e) => set("job_id", e.target.value || null)} /></Field>
      </div>
      <fieldset><legend className="mb-3 font-semibold">Choose the steps to run</legend><div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {([ ["analyse_resumes", "Resume analysis"], ["github", "GitHub analysis"], ["rank", "Rank candidates"], ["placement", "Map placement data"] ] as const).map(([key, label]) =>
          <label key={key} className="flex items-center gap-2 rounded-md border border-line p-3 text-sm"><input type="checkbox" checked={options[key]} disabled={key === "analyse_resumes" && !!source} onChange={(e) => toggleStep(key, e.target.checked)} />{label}</label>)}
      </div></fieldset>
      <p className="text-xs text-muted">Each step works on its own or together. Resume analysis runs first, followed by GitHub, placement mapping and ranking.</p>
    </Panel>
    {(options.rank || options.advanced_ranking) && <Panel className="space-y-4 p-5">
      <h2 className="font-semibold">Job requirements and scoring</h2>
      <Field label="Job description"><textarea className={area} rows={4} maxLength={20000} value={options.job_description} onChange={(e) => set("job_description", e.target.value)} /></Field>
      <Button type="button" disabled={!options.job_description.trim() || skills.isPending} onClick={() => skills.mutate()}>Extract skills from description</Button>
      {skills.error && <ErrorNote error={skills.error} />}
      <div className="grid gap-4 sm:grid-cols-2"><Field label="Must-have skills" hint="Comma-separated skills; “Django or FastAPI” means either one counts."><textarea className={area} rows={3} value={options.must_have} onChange={(e) => set("must_have", e.target.value)} /></Field>
        <Field label="Good-to-have skills"><textarea className={area} rows={3} value={options.good_to_have} onChange={(e) => set("good_to_have", e.target.value)} /></Field></div>
      {numberField("top_n", "Top candidates to highlight", 1, 500)}
      <details className="rounded-md border border-line p-4"><summary className="cursor-pointer text-sm font-medium">Adjust ranking weights</summary><div className="mt-4 space-y-4">
        <p className="text-xs text-muted">More must-have matches rank first. Weights determine evidence strength among equal matches; set a source to zero to ignore it.</p>
        {checkbox("count_github", "Count GitHub evidence in skill ranking")}
        {weights("weights", { experience: "Experience / internships", projects: "Projects", github: "GitHub code", certifications: "Certifications", listed: "Listed on resume" })}
      </div></details>
      {checkbox("advanced_ranking", "Also calculate evidence priorities (P1 / P2 / P3)")}
      {options.advanced_ranking && <div className="space-y-4 rounded-md bg-sunken p-4">
        <div className="grid gap-4 sm:grid-cols-2">{numberField("technology_threshold", "Minimum technology match (%)", 0, 100)}{numberField("min_matching_projects", "Minimum matching resume projects", 0, 20)}</div>
        {weights("priority_weights", { github: "GitHub evidence", project: "Project evidence", experience: "Work evidence" })}
        <p className="text-xs text-muted">P1 uses GitHub, project and work evidence; P2 uses GitHub and project evidence; P3 uses project evidence. Thresholds and unavailable evidence are reported separately.</p>
      </div>}
    </Panel>}
    <Panel className="space-y-4 p-5">
      <h2 className="font-semibold">Candidate input</h2>
      {source ? <><Note>Using the saved results from <strong>{sourceRun.data?.title || source}</strong>. The original run is preserved.</Note>
        <Button type="button" disabled={!sourceRun.data} onClick={() => { const previous = sourceRun.data!; setOptions((old) => ({ ...old,
          must_have: previous.must.map((group) => group.join(" or ")).join(", "), good_to_have: previous.good.map((group) => group.join(" or ")).join(", "),
          job_description: previous.options.job_description || "", weights: previous.options.weights || old.weights,
          priority_weights: previous.options.priority_weights || old.priority_weights, advanced_ranking: !!previous.options.advanced_ranking,
          technology_threshold: previous.options.technology_threshold ?? old.technology_threshold,
          min_matching_projects: previous.options.min_matching_projects ?? old.min_matching_projects })); }}>Copy previous requirements and weights</Button></> : <>
        {!options.analyse_resumes && <Field label="Input format"><Select value={options.input_type} onChange={(e) => set("input_type", e.target.value as ToolOptions["input_type"])}>
          {options.github && <option value="github">GitHub links</option>}<option value="results">Saved results / placement CSV</option>
        </Select></Field>}
        <Field label="Upload CSV or Excel" hint="All columns are preserved when using saved results."><input className="block w-full text-sm" type="file" accept=".csv,.xlsx,.xlsm" onChange={(e) => { const file = e.target.files?.[0]; if (file) upload.mutate(file); }} /></Field>
        {upload.error && <ErrorNote error={upload.error} />}{upload.isPending && <p className="text-sm text-muted">Reading file…</p>}
        {fileColumns.length > 0 && <details className="rounded-md border border-line p-3"><summary className="cursor-pointer text-sm">Column mapping (optional)</summary><div className="mt-3 grid gap-3 sm:grid-cols-2">{Object.entries({ phone: "Phone / mobile", name: "Name", resume_link: "Resume link", github_profile: "GitHub profile" }).map(([key, label]) => <Field key={key} label={label}><Select value={options.columns[key] || ""} onChange={(e) => set("columns", { ...options.columns, [key]: e.target.value })}><option value="">Auto-detect</option>{fileColumns.map((col) => <option key={col}>{col}</option>)}</Select></Field>)}</div></details>}
        <Field label={options.input_type === "github" ? "Paste GitHub links" : options.input_type === "results" ? "Paste saved results" : "Or paste phone numbers and resume links"}
          hint={options.input_type === "github" ? "One GitHub link per line; a phone number is optional." : options.input_type === "results" ? "Include the header row. Placement-only needs a phone/mobile column." : "Public PDF, DOCX, TXT, Google Drive and Google Docs links. Include phone and resume-link columns."}>
          <textarea className={area + " font-mono"} rows={6} maxLength={5_000_000} required value={options.text} onChange={(e) => set("text", e.target.value)} placeholder={options.input_type === "github" ? "https://github.com/username" : "phone,resume_link,name\n9876543210,https://example.com/resume.pdf,Asha"} />
        </Field>
        <Button type="button" disabled={!options.text.trim() || preview.isPending} onClick={() => preview.mutate()}>Check candidates</Button>
        {preview.error && <ErrorNote error={preview.error} />}
        {preview.data && <><Note tone="good">{preview.data.candidates.length} candidates ready. {preview.data.duplicates > 0 && `${preview.data.duplicates} duplicate rows removed.`}</Note>
          <Table head={["Name", "Mobile", "Input link"]}>{preview.data.candidates.slice(0, 8).map((row, index) => <tr key={index}><Td>{row.name || "—"}</Td><Td>{row.phone || "—"}</Td><Td className="max-w-xs truncate">{cell(row.resume_link || row.github_profile) || "Saved result"}</Td></tr>)}</Table></>}
      </>}
    </Panel>
    {options.analyse_resumes && <Panel className="space-y-4 p-5"><h2 className="font-semibold">Resume analysis options</h2>
      <div className="grid gap-4 sm:grid-cols-2">{numberField("workers", "Parallel downloads", 1, 50)}<Field label="Matching engine"><Select value={options.engine} onChange={(e) => set("engine", e.target.value as "regex" | "flashtext")}><option value="regex">Regex dictionary</option><option value="flashtext" disabled={!config.data?.flashtext_available}>FlashText</option></Select></Field></div>
      <div className="grid gap-3 sm:grid-cols-2">{checkbox("run_tech", "Match technologies")}{checkbox("run_projects", "Extract individual projects")}{checkbox("include_raw", "Keep raw extracted text for inspection and export")}{checkbox("reuse_progress", "Continue from saved progress (7-day cache)")}</div>
      <Field label="Extra technologies for this run" hint="One per line: “Category: Name1, Name2” or a technology name."><textarea className={area} rows={3} value={options.extra_technologies} onChange={(e) => set("extra_technologies", e.target.value)} /></Field>
      {checkbox("use_gemini", "Use Gemini to improve project / experience extraction and read unreadable PDFs", !config.data?.gemini_available)}
      {options.use_gemini && <><Note>Gemini receives redacted resume text. Unreadable PDFs are sent as files. Rule-based results are kept when assistance fails. Model: {config.data?.gemini_model}.</Note>{numberField("gemini_max_calls", "Maximum Gemini extraction calls", 1, 5000)}</>}
      {!config.data?.gemini_available && <p className="text-xs text-muted">Configure GEMINI_API_KEY on the backend to enable Gemini extraction and shortlist review.</p>}
      <p className="text-xs text-muted">Scanned PDF OCR: {config.data?.ocr_available ? "available" : "install the optional OCR requirements, or enable Gemini assistance"}.</p>
    </Panel>}
    {options.github && <Panel className="space-y-4 p-5"><h2 className="font-semibold">GitHub analysis options</h2>
      <div className="grid gap-4 sm:grid-cols-2"><Field label="Repository scan method"><Select value={options.scan_method} onChange={(e) => set("scan_method", e.target.value as ToolOptions["scan_method"])}><option value="api">GitHub API</option><option value="hybrid">API with Git fallback when quota is low</option><option value="clone">Git clone</option></Select></Field>{numberField("github_parallel_requests", "Parallel GitHub API requests", 1, 32)}</div>
      {!config.data?.github_available && <Note tone="warn">Configure GITHUB_TOKEN or GITHUB_TOKENS for API scans. Git clone can run without a token with a lower listing quota.</Note>}
      <div className="grid gap-4 sm:grid-cols-2">{numberField("max_repos", "Maximum repositories listed per account", 10, 500)}{numberField("initial_repo_budget", "Initial repositories to analyse", 1, 500)}</div>
      <div className="grid gap-3 sm:grid-cols-2">{checkbox("skip_forks", "Skip forked repositories")}{checkbox("all_profiles", "Analyse every GitHub account found")}{checkbox("exhaustive_github", "Analyse all listed repositories")}</div>
      <Field label="Repository relevance requirements" hint="One required technology or OR group per line. Job skills are used when empty."><textarea className={area} rows={3} value={options.relevance_requirements} onChange={(e) => set("relevance_requirements", e.target.value)} /></Field>
      <Field label="GitHub accounts to ignore"><textarea className={area} rows={2} value={options.blocked_accounts} onChange={(e) => set("blocked_accounts", e.target.value)} /></Field>
      <p className="text-xs text-muted">Repository cache: {config.data?.shared_cache_available ? "shared Postgres cache configured" : "local SQLite cache; set TECH_CACHE_URL to share results with teammates"}. Credentials stay on the server.</p>
    </Panel>}
    {options.placement && <Panel className="space-y-4 p-5"><h2 className="font-semibold">Placement data</h2>
      <Field label="Placement Google Sheet link or ID" hint="Reads Competency Pool Main, Main, and Offline Attended - Old Process. The sheet is never changed."><Input value={options.placement_sheet} placeholder={config.data?.placement_sheet || "Google Sheet link / ID"} onChange={(e) => set("placement_sheet", e.target.value)} /></Field>
      <p className="text-sm text-muted">Adds competency levels, TR statuses, bucket and coding exam score by phone. Relevant competency levels break ties between equal must-have matches.</p>
      {config.data?.service_account_email && <Note>Share the placement sheet as Viewer with {config.data.service_account_email}.</Note>}
      {!config.data?.placement_available && <Note tone="warn">Configure the backend Google service account before mapping placement data.</Note>}
    </Panel>}
    {!hasStep && <Note tone="warn">Choose at least one step.</Note>}
    {create.error && <ErrorNote error={create.error} />}
    <Button type="submit" variant="primary" disabled={create.isPending || !hasStep || (!source && !options.text.trim())}>{create.isPending ? "Starting…" : options.analyse_resumes && options.rank ? "Analyse and rank resumes" : "Run selected steps"}</Button>
  </form>;
}
