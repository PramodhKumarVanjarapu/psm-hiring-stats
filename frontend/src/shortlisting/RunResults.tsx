import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { Button, Dialog, Empty, ErrorNote, Field, Input, Loading, Note, PageHeader, Pager, Panel, Select, Table, Td } from "../components/ui";
import { date } from "../format";
import { downloadResults } from "./files";
import { Filters } from "./Filters";
import { BASE, cell, labels, numeric, type ApplyPreview, type DataRow, type FilterSpec, type QueryResults, type ResultQuery, type Shortlist, type ToolConfig } from "./types";

const preferred = ["rank", "final_rank", "priority", "name", "phone", "score", "must_have_matched", "in_experience", "in_projects", "in_github", "missing_skills", "competency_levels", "tr_status", "bucket", "coding_score", "resume_link"];

function Evidence({ row }: { row: DataRow }) {
  const groups = [
    ["Processing status", ["status", "error_stage", "error", "warnings", "evidence_review_flags"]],
    ["Skills and projects", ["technologies", "tech_skills", "projects_summary", "external_projects", "internal_projects", "projects_json", "technology_matches", "sections_metadata"]],
    ["Experience and internships", ["experience_summary", "internship_summary", "experience_evidence_details", "internship_evidence_details"]],
    ["GitHub evidence", ["github_profile", "github_status", "github_notes", "github_confidence", "github_candidates", "github_evidence_details", "verified_project_repositories", "project_repo_match_confidence", "repository_activity_details"]],
    ["Evidence priorities", ["priority", "ranking_reason", "ranking_warnings", "technology_match_percentage", "evidence_score", "matching_projects_count", "matching_project_names", "project_threshold_met", "technology_threshold_met", "screening_status"]],
    ["Placement data", ["competency_levels", "tr_status", "bucket", "coding_score"]],
    ["Gemini review", ["final_rank", "gemini_fit", "gemini_reason", "gemini_strengths", "gemini_gaps", "gemini_assist"]],
    ["Raw extracted text", ["raw_text"]],
  ] as const;
  return <div className="space-y-4 text-sm">{groups.map(([title, keys]) => keys.some((key) => cell(row[key])) ? <details open={title === "Processing status" || title === "Skills and projects"} key={title} className="rounded-md border border-line p-3"><summary className="cursor-pointer font-semibold">{title}</summary><div className="mt-3 space-y-3">{keys.map((key) => cell(row[key]) ? <div key={key}><h3 className="text-xs font-medium text-muted">{labels[key] || key.replaceAll("_", " ")}</h3><pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words font-sans">{cell(row[key])}</pre></div> : null)}</div></details> : null)}<p className="text-xs text-muted">Long on-screen evidence is shortened. JSON exports retain the full stored evidence.</p></div>;
}

export function RunResults({ id }: { id: string }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const [filters, setFilters] = useState<FilterSpec[]>([]);
  const [combine, setCombine] = useState<"AND" | "OR">("AND");
  const [search, setSearch] = useState("");
  const [topOnly, setTopOnly] = useState(false);
  const [reviewedOnly, setReviewedOnly] = useState(false);
  const [sort, setSort] = useState("rank");
  const [columns, setColumns] = useState<string[]>([]);
  const [columnSearch, setColumnSearch] = useState("");
  const [diagnostics, setDiagnostics] = useState(true);
  const [raw, setRaw] = useState(false);
  const [excelPhone, setExcelPhone] = useState(false);
  const [kind, setKind] = useState("csv");
  const [skip, setSkip] = useState(0);
  const [selected, setSelected] = useState<string[]>([]);
  const [priority, setPriority] = useState("P1");
  const [preview, setPreview] = useState<ApplyPreview | null>(null);
  const [detail, setDetail] = useState<DataRow | null>(null);
  const [updated, setUpdated] = useState<number | null>(null);
  const [reviewCount, setReviewCount] = useState(20);
  const [wanted, setWanted] = useState(20);
  const config = useQuery({ queryKey: ["shortlist-config"], queryFn: () => api<ToolConfig>(BASE + "/config") });
  const run = useQuery({ queryKey: ["shortlist", id], queryFn: () => api<Shortlist>(`${BASE}/${id}`),
    refetchInterval: (query) => ["queued", "running"].includes(query.state.data?.status || "") || ["queued", "running"].includes(query.state.data?.review_status || "") ? 2000 : false });
  const doc = run.data;
  const busy = !!doc && ["queued", "running"].includes(doc.status);
  const reviewBusy = !!doc && ["queued", "running"].includes(doc.review_status || "");
  const query: ResultQuery = { filters: filters.map(({ id: _id, ...filter }) => filter), combine, search, top_only: topOnly,
    reviewed_only: reviewedOnly, sort, columns, include_diagnostics: diagnostics, include_raw: raw, excel_phone: excelPhone, limit: 50, skip };
  const [debounced, setDebounced] = useState<ResultQuery>(query);
  const signature = JSON.stringify(query);
  useEffect(() => { const timer = setTimeout(() => setDebounced(JSON.parse(signature) as ResultQuery), 250); return () => clearTimeout(timer); }, [signature]);
  const results = useQuery({ queryKey: ["shortlist-query", id, debounced],
    queryFn: () => api<QueryResults>(`${BASE}/${id}/query`, { method: "POST", body: debounced }),
    enabled: !!doc, refetchInterval: busy || reviewBusy ? 2000 : false });
  useEffect(() => { void qc.invalidateQueries({ queryKey: ["shortlist-query", id] }); }, [qc, id, doc?.status, doc?.review_status]);
  const exportFile = useMutation({ mutationFn: () => downloadResults(id, kind, { ...query, skip: 0, limit: 500 }) });
  const selectMatching = useMutation({ mutationFn: () => api<QueryResults>(`${BASE}/${id}/query`, { method: "POST", body: { ...query, skip: 0, limit: 500 } }),
    onSuccess: (data) => { setSelected([...new Set(data.items.filter((row) => numeric(row.rank) <= 500 && /^\d{10}$/.test(row.phone)).map((row) => row.phone))]); setUpdated(null); setPreview(null); } });
  const apply = useMutation({ mutationFn: (token?: string) => api<ApplyPreview | { updated: number }>(`${BASE}/${id}/apply`, { method: "POST", body: { phones: selected, priority, preview_token: token || null } }),
    onSuccess: (data) => { if ("updated" in data) { setUpdated(data.updated); setSelected([]); setPreview(null); void qc.invalidateQueries(); } else setPreview(data); } });
  const resume = useMutation({ mutationFn: () => api<Shortlist>(`${BASE}/${id}/resume`, { method: "POST" }), onSuccess: () => void qc.invalidateQueries({ queryKey: ["shortlist", id] }) });
  const review = useMutation({ mutationFn: () => api<Shortlist>(`${BASE}/${id}/review`, { method: "POST", body: { count: reviewCount, wanted } }), onSuccess: () => void qc.invalidateQueries({ queryKey: ["shortlist", id] }) });
  function resetSelection(values: string[]) { setSelected(values); setUpdated(null); setPreview(null); apply.reset(); }
  if (run.isLoading) return <Loading />;
  if (run.error) return <ErrorNote error={run.error} />;
  if (!doc) return null;
  const data = results.data;
  const available = data?.available_columns || [];
  const visible = columns.length ? (data?.columns || columns) : preferred.filter((key) => available.includes(key));
  const hasRank = available.includes("rank");
  return <>
    <PageHeader title={doc.title} sub={<>{date(doc.created_at, true)}{doc.job_id && <> · <Link className="text-primary hover:underline" to={`/jobs/${encodeURIComponent(doc.job_id)}`}>{doc.job_id}</Link></>}</>}
      actions={<><Link to="/resume-shortlisting"><Button>New shortlist</Button></Link>{can("editor") && !busy && <Link to={`/resume-shortlisting?source=${id}${doc.job_id ? `&job=${encodeURIComponent(doc.job_id)}` : ""}`}><Button>Use these results / rerank</Button></Link>}</>} />
    <Panel className="mb-5 space-y-3 p-5"><div className="flex flex-wrap justify-between gap-3"><strong className="capitalize">{doc.status}</strong><span className="text-sm text-muted">{doc.completed} / {doc.total} processed · {doc.succeeded} readable · {doc.failed} failed · {doc.reused || 0} reused</span></div>
      <p role="status" className="text-sm">{doc.message}</p><progress className="h-2 w-full accent-primary" max={doc.total} value={doc.completed} aria-label="Resumes processed" />
      {!!doc.must.length && <p className="text-sm text-muted">Must have: {doc.must.map((group) => group.join(" or ")).join(", ")}{!!doc.good.length && <> · Good to have: {doc.good.map((group) => group.join(" or ")).join(", ")}</>}</p>}
      {doc.status === "failed" && can("editor") && <Button disabled={resume.isPending} onClick={() => resume.mutate()}>Resume saved progress</Button>}
      {resume.error && <ErrorNote error={resume.error} />}{doc.warnings?.map((warning) => <Note key={warning} tone="warn">{warning}</Note>)}
    </Panel>
    {hasRank && can("editor") && <details className="mb-5 rounded-lg border border-line bg-surface p-4"><summary className="cursor-pointer font-semibold">Gemini shortlist review</summary><div className="mt-4 space-y-4">
      <p className="text-sm text-muted">Gemini reads projects, experience and skills with contact details removed. It produces a separate shortlist with reasons; your skill ranking stays available. Model: {config.data?.gemini_review_model}.</p>
      {!config.data?.gemini_available && <Note>Configure GEMINI_API_KEY on the backend to enable this review.</Note>}
      <div className="grid gap-4 sm:grid-cols-3"><Field label="Candidates Gemini should read"><Input type="number" min={1} max={Math.max(doc.succeeded, 1)} value={reviewCount} onChange={(e) => setReviewCount(Number(e.target.value))} /></Field><Field label="Final shortlist size"><Input type="number" min={1} max={reviewCount} value={wanted} onChange={(e) => setWanted(Number(e.target.value))} /></Field>
        <div className="self-end"><Button variant="primary" disabled={!config.data?.gemini_available || busy || reviewBusy || review.isPending || !reviewCount || !wanted || wanted > reviewCount} onClick={() => review.mutate()}>Review {reviewCount} candidates with Gemini</Button></div></div>
      {review.error && <ErrorNote error={review.error} />}{doc.review_message && <Note>{doc.review_message}</Note>}
    </div></details>}
    <Filters columns={available} filters={filters} setFilters={(next) => { setFilters(next); setSkip(0); }} combine={combine} setCombine={(value) => { setCombine(value); setSkip(0); }} />
    <div className="mb-4 flex flex-wrap items-center gap-3"><Input className="max-w-xs" aria-label="Search shortlist" placeholder="Search all result fields" value={search} onChange={(e) => { setSearch(e.target.value); setSkip(0); }} />
      {hasRank && <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={topOnly} onChange={(e) => { setTopOnly(e.target.checked); setSkip(0); }} />Top {doc.top_n} only</label>}
      {doc.review_status === "done" && <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={reviewedOnly} onChange={(e) => { setReviewedOnly(e.target.checked); setSort(e.target.checked ? "final_rank" : "rank"); setSkip(0); }} />Gemini shortlist only</label>}
      <Select className="w-auto" value={sort} aria-label="Sort results" onChange={(e) => { setSort(e.target.value); setSkip(0); }}><option value="rank">Skill rank</option>{available.includes("priority_rank") && <option value="priority_rank">Evidence priority</option>}{available.includes("final_rank") && <option value="final_rank">Gemini rank</option>}<option value="phone">Mobile</option></Select>
      <span className="ml-auto text-sm text-muted">{data?.total ?? 0} matching candidates</span>
    </div>
    <details className="mb-4 rounded-lg border border-line bg-surface p-4"><summary className="cursor-pointer text-sm font-semibold">Columns and exports</summary><div className="mt-4 space-y-4">
      <p className="text-xs text-muted">Choose columns to use the same selection in the table and exports. With none selected, the table shows key fields and exports include all available columns.</p>
      <Input aria-label="Search columns" placeholder="Find a column" value={columnSearch} onChange={(e) => setColumnSearch(e.target.value)} />
      <div className="grid max-h-64 gap-2 overflow-auto sm:grid-cols-2 lg:grid-cols-3">{available.filter((col) => col.toLowerCase().includes(columnSearch.toLowerCase())).map((column) => <label key={column} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={columns.includes(column)} onChange={(e) => setColumns(e.target.checked ? [...columns, column] : columns.filter((col) => col !== column))} />{labels[column] || column.replaceAll("_", " ")}</label>)}</div>
      <div className="flex flex-wrap gap-2"><Button onClick={() => setColumns(available)}>Select all columns</Button><Button onClick={() => setColumns([])}>Default columns</Button></div>
      <div className="flex flex-wrap gap-4">{[["Include diagnostics and evidence", diagnostics, setDiagnostics], ["Include raw text / section text", raw, setRaw], ["Excel-safe phone numbers in CSV", excelPhone, setExcelPhone]].map(([label, value, setter]) => <label key={String(label)} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={value as boolean} onChange={(e) => (setter as (value: boolean) => void)(e.target.checked)} />{label as string}</label>)}</div>
    </div></details>
    <div className="mb-5 flex flex-wrap items-center gap-3"><Select className="w-auto" value={kind} aria-label="Export format" onChange={(e) => setKind(e.target.value)}><option value="csv">CSV</option><option value="xlsx">Excel (.xlsx)</option><option value="json">JSON (full evidence)</option></Select>
      <Button disabled={exportFile.isPending || !data?.total || !!data.ignored.length} onClick={() => exportFile.mutate()}>{exportFile.isPending ? "Preparing…" : "Download filtered results"}</Button>
      <p className="text-xs text-muted">Exports include all matching rows across pages. Spreadsheet cells are capped; JSON retains full cell content.</p>
    </div>
    {exportFile.error && <ErrorNote error={exportFile.error} />}{results.error && <ErrorNote error={results.error} />}
    {!!data?.ignored.length && <Note tone="warn">Incomplete filters: {data.ignored.join("; ")}. Fix these before exporting.</Note>}
    {!!data?.notes.length && <Note>{data.notes.join(" ")}</Note>}
    {hasRank && doc.job_id && doc.status === "done" && can("editor") && <Panel className="mb-4 flex flex-wrap items-end gap-3 p-4">
      <Button disabled={selectMatching.isPending || !data?.total || !!data.ignored.length} onClick={() => selectMatching.mutate()}>Select matching candidates</Button><Button disabled={!selected.length} onClick={() => resetSelection([])}>Clear selection</Button>
      <Field label="RS priority"><Select value={priority} onChange={(e) => { setPriority(e.target.value); apply.reset(); setPreview(null); }}>{["P1", "P2", "P3"].map((value) => <option key={value}>{value}</option>)}</Select></Field>
      <Button variant="primary" disabled={!selected.length || apply.isPending} onClick={() => apply.mutate(undefined)}>Review RS update ({selected.length})</Button>
      {updated !== null && <Note tone="good">Updated RS for {updated} candidates.</Note>}{selectMatching.error && <ErrorNote error={selectMatching.error} />}{apply.error && <ErrorNote error={apply.error} />}
    </Panel>}
    {results.isLoading ? <Loading /> : !data?.items.length ? <Empty title={busy ? "Results will appear as candidates are processed" : "No candidates match these filters"} /> : <>
      <Table head={["", ...visible.map((column) => labels[column] || column.replaceAll("_", " ")), ""]}>{data.items.map((row) => <tr key={row.row_id}>
        <Td>{hasRank && doc.job_id && can("editor") && doc.status === "done" && <input type="checkbox" aria-label={`Select ${row.name || row.phone}`} checked={selected.includes(row.phone)} disabled={numeric(row.rank) > 500 || !/^\d{10}$/.test(row.phone)} onChange={(e) => resetSelection(e.target.checked ? [...new Set([...selected, row.phone])] : selected.filter((phone) => phone !== row.phone))} />}</Td>
        {visible.map((column) => <Td key={column} className="max-w-xs"><div className="max-h-24 overflow-auto whitespace-pre-wrap break-words text-xs">{["resume_link", "github_profile"].includes(column) && /^https?:\/\//.test(cell(row[column])) ? <a href={cell(row[column])} target="_blank" rel="noreferrer" className="text-primary hover:underline">Open</a> : cell(row[column]) || "—"}</div></Td>)}
        <Td><Button onClick={() => setDetail(row)}>Details</Button></Td>
      </tr>)}</Table><Pager total={data.total} skip={skip} limit={50} onChange={setSkip} />
    </>}
    <Dialog open={!!detail} onClose={() => setDetail(null)} title={detail?.name || detail?.phone || "Candidate evidence"} wide>{detail && <Evidence row={detail} />}</Dialog>
    <Dialog open={!!preview} onClose={() => { if (!apply.isPending) setPreview(null); }} title={`Update RS for ${doc.job_id}`} wide>{preview && <div className="space-y-4"><Note>{preview.ready} changes ready. Candidates outside this job's TA list are skipped.</Note><div className="max-h-80 overflow-auto"><Table head={["Candidate", "Previous", "New", "Check"]}>{preview.items.map((item) => <tr key={item.identity}><Td>{item.name || item.identity}</Td><Td>{item.previous || "—"}</Td><Td>{item.value || "—"}</Td><Td>{item.message}</Td></tr>)}</Table></div>{apply.error && <ErrorNote error={apply.error} />}<div className="flex justify-end gap-2"><Button disabled={apply.isPending} onClick={() => setPreview(null)}>Cancel</Button><Button variant="primary" disabled={apply.isPending || !!preview.errors || !preview.ready} onClick={() => apply.mutate(preview.preview_token)}>Confirm RS update</Button></div></div>}</Dialog>
  </>;
}
