import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError, download } from "../api";
import { useAuth } from "../auth";
import { DeleteRecordDialog } from "../components/DeleteRecord";
import { FunnelStrip } from "../components/FunnelStrip";
import { SheetSyncButton } from "../components/SheetSyncButton";
import { BucketFunnelTable, PriorityTables, StageSummaryTable, countsOf, missingOf } from "../components/StageViews";
import { Button, CategoryTag, Dialog, Empty, ErrorNote, Field, Input, LabelChip, Loading, Note, PageHeader, Pager, Section, Select, Table, Tabs, Td, Th } from "../components/ui";
import { date, num } from "../format";
import { TRACKER_PATH } from "../interviews/types";
import { STAGES, STAGE_LABELS, type Candidate, type Job, type Paged, type RunStats } from "../types";
import { StageUploadDialog } from "./StageUploadDialog";
import { SharingBatches } from "./SharingBatches";
import { useSharingBatches } from "./sharingData";

const LIMIT = 50;

function ShortlistingRemarks({ job }: { job: Job }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const [draft, setDraft] = useState<{ previous: string; remarks: string } | null>(null);
  const current = job.shortlisting_remarks ?? "";
  const remarks = draft?.remarks ?? current;
  const queryKey = ["job"];
  const save = useMutation({
    mutationFn: (edit: { previous: string; remarks: string }) =>
      api(`/api/v1/jobs/${encodeURIComponent(job.job_key)}/remarks`, { method: "PATCH", body: edit }),
    onSuccess: async () => { await qc.invalidateQueries({ queryKey }); setDraft(null); },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) void qc.invalidateQueries({ queryKey });
    },
  });
  const changed = remarks.trim() !== current;
  if (!can("editor")) {
    return <p className="max-w-3xl whitespace-pre-wrap break-words text-sm">{current || "No shortlisting remarks yet."}</p>;
  }

  return (
    <form className="max-w-3xl space-y-4" onSubmit={(event) => {
      event.preventDefault();
      if (!save.isPending && changed && draft) save.mutate(draft);
    }}>
      <Field label="How candidates were shortlisted">
        <textarea className="w-full rounded-md border border-line bg-surface px-3 py-2 text-sm"
          rows={6} maxLength={2000} value={remarks} disabled={save.isPending}
          onChange={(event) => setDraft({ previous: draft?.previous ?? current, remarks: event.target.value })} />
      </Field>
      {save.error && <ErrorNote error={save.error} />}
      {save.isSuccess && !draft && <Note tone="good">Shortlisting remarks saved.</Note>}
      <div className="flex gap-2">
        <Button type="submit" variant="primary" disabled={save.isPending || !changed}>
          {save.isPending ? "Saving…" : "Save remarks"}
        </Button>
        {draft && <Button type="button" disabled={save.isPending} onClick={() => { setDraft(null); save.reset(); }}>Cancel</Button>}
      </div>
    </form>
  );
}

function Candidates({ jobId }: { jobId: string }) {
  const { can } = useAuth();
  const [f, setF] = useState({ label: "", category: "", bucket: "", sharing_batch: "", q: "" });
  const [skip, setSkip] = useState(0);
  const [err, setErr] = useState<unknown>(null);
  const [uploadOpen, setUploadOpen] = useState(false);
  const batches = useSharingBatches(jobId);
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => {
    setF({ ...f, [k]: e.target.value });
    setSkip(0);
  };
  const filters = { ...f, stage: "SP" };
  const q = useQuery({
    queryKey: ["candidates", jobId, filters, skip, LIMIT],
    queryFn: () => api<Paged<Candidate>>(`/api/v1/jobs/${encodeURIComponent(jobId)}/candidates`, { query: { ...filters, limit: LIMIT, skip } }),
    placeholderData: keepPreviousData,
  });

  return (
    <>
      <div className="mb-4 grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <Input className="sm:col-span-3 lg:col-span-2" type="search" placeholder="Name, mobile, email…" value={f.q} onChange={set("q")} aria-label="Search candidates" />
        <Select value={f.label} onChange={set("label")} aria-label="SP priority">
          <option value="">Any SP priority</option>
          {STAGE_LABELS.SP?.concat("Other / blank").map((label) => <option key={label}>{label}</option>)}
        </Select>
        <Select value={f.category} onChange={set("category")} aria-label="Category">
          <option value="">Any product</option><option>Academy</option><option>Intensive</option><option>External</option>
        </Select>
        <Select value={f.bucket} onChange={set("bucket")} aria-label="Bucket">
          <option value="">Any bucket</option>{["A", "B", "C", "D"].map((b) => <option key={b} value={b}>Bucket {b}</option>)}
        </Select>
        <Select value={f.sharing_batch} onChange={set("sharing_batch")} aria-label="Sharing batch">
          <option value="">Any batch</option>
          {batches.data?.batches.filter((batch) => batch.status === "confirmed").map((batch) => (
            <option key={batch.number} value={batch.number}>Batch {batch.number}</option>
          ))}
        </Select>
      </div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <span className="num text-sm text-muted">{q.data ? `${num(q.data.total)} SP ${q.data.total === 1 ? "profile" : "profiles"}` : ""}</span>
        <div className="flex flex-wrap gap-2">
          {can("editor") && <Button type="button" onClick={() => setUploadOpen(true)}>Bulk upload stage</Button>}
          <Button onClick={() => download(`/api/v1/jobs/${encodeURIComponent(jobId)}/candidates.csv`, filters).catch(setErr)}>Export CSV</Button>
        </div>
      </div>
      {!!err && <div className="mb-3"><ErrorNote error={err} /></div>}
      {q.isLoading ? <Loading /> : q.error ? <ErrorNote error={q.error} /> : !q.data?.items.length ? (
        <Empty title="No SP profiles match these filters" />
      ) : (
        <>
          <Table head={["Name", "Mobile", "Product", "Bucket", "TR", ...STAGES, "Batch"]}>
            {q.data.items.map((c) => (
              <tr key={c.student_id}>
                <Td><Link className="font-medium text-primary hover:underline" to={`/students/${c.student_id}`}>{c.name || "Unnamed"}</Link></Td>
                <Td className="num whitespace-nowrap">{c.mobile || c.emails[0] || "–"}</Td>
                <Td><CategoryTag category={c.category} /></Td>
                <Td>{c.bucket || <span className="text-faint">–</span>}</Td>
                <Td>{c.tr_cleared ? <span className="text-good">Cleared</span> : <span className="text-faint">No</span>}</Td>
                {STAGES.map((s) => (
                  <Td key={s}>{s === "TA" ? (c.stages.TA ? <span className="text-muted">Yes</span> : <span className="text-faint">–</span>)
                    : <LabelChip label={c.stages[s]} />}</Td>
                ))}
                <Td>{c.sharing_batch ? `Batch ${c.sharing_batch}` : "—"}</Td>
              </tr>
            ))}
          </Table>
          <Pager total={q.data.total} skip={skip} limit={LIMIT} onChange={setSkip} />
        </>
      )}
      {uploadOpen && <StageUploadDialog jobId={jobId}
        onClose={() => setUploadOpen(false)} />}
    </>
  );
}

function History({ jobId }: { jobId: string }) {
  const q = useQuery({ queryKey: ["runs", jobId], queryFn: () => api<RunStats[]>(`/api/v1/jobs/${encodeURIComponent(jobId)}/runs`) });
  if (q.isLoading) return <Loading />;
  if (q.error) return <ErrorNote error={q.error} />;
  return (
    <Table head={["Run date", "Saved", ...STAGES.map((s) => <Th num key={s}>{s}</Th>), "Students", ""]}>
      {q.data!.map((r) => (
        <tr key={r.run_id}>
          <Td className="whitespace-nowrap">{date(r.run_at, true)}</Td>
          <Td className="whitespace-nowrap text-muted">{date(r.saved_at, true)}</Td>
          {STAGES.map((s) => <Td num key={s}>{num(r.stages[s]?.unique)}</Td>)}
          <Td className="whitespace-nowrap text-muted">{r.save_summary ? `${num(r.save_summary.students_created)} new, ${num(r.save_summary.students_merged)} merged` : "–"}</Td>
          <Td>{r.is_latest && <span className="rounded bg-good-bg px-1.5 py-0.5 text-xs font-medium text-good">Latest</span>}</Td>
        </tr>
      ))}
    </Table>
  );
}

function EditDetails({ job, onClose }: { job: Job; onClose: () => void }) {
  const qc = useQueryClient();
  const [company, setCompany] = useState(job.company || "");
  const [role, setRole] = useState(job.role || "");
  const m = useMutation({
    mutationFn: () => api<Job>(`/api/v1/jobs/${encodeURIComponent(job.job_id)}`, { method: "PATCH", body: { company, role } }),
    onSuccess: () => { qc.invalidateQueries(); onClose(); },
  });
  return (
    <div className="space-y-4">
      <Field label="Company"><Input value={company} onChange={(e) => setCompany(e.target.value)} /></Field>
      <Field label="Role"><Input value={role} onChange={(e) => setRole(e.target.value)} /></Field>
      {m.error && <ErrorNote error={m.error} />}
      <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={m.isPending} onClick={() => m.mutate()}>Save details</Button></div>
    </div>
  );
}

export function JobPage() {
  const { jobId = "" } = useParams();
  const { can } = useAuth();
  const navigate = useNavigate();
  const [tab, setTab] = useState<"candidates" | "sharing" | "summary" | "priority" | "buckets" | "remarks" | "history">("candidates");
  const [dialog, setDialog] = useState<"" | "edit" | "delete">("");
  const q = useQuery({ queryKey: ["job", jobId], queryFn: () => api<Job>(`/api/v1/jobs/${encodeURIComponent(jobId)}`) });
  if (q.isLoading) return <Loading />;
  if (q.error) return <ErrorNote error={q.error} />;
  const job = q.data!;
  const st = job.latest_stats;

  return (
    <>
      <PageHeader
        title={job.job_id}
        sub={<>
          {job.company ? <Link className="text-primary hover:underline" to={`/companies/${encodeURIComponent(job.company)}`}>{job.company}</Link> : "No company set"}
          {job.role && <> – {job.role}</>}
          {st && <span className="ml-2 text-faint">Last run {date(st.run_at, true)}</span>}
        </>}
        actions={<>
          {can("editor") && <Link to={`/resume-shortlisting?job=${encodeURIComponent(job.job_id)}`}><Button>Shortlist resumes</Button></Link>}
          <Link to={TRACKER_PATH + "/drives/" + encodeURIComponent(job.job_key)}
            className="inline-flex items-center rounded-md border border-line bg-surface px-3.5 py-2 text-sm font-medium hover:bg-sunken">Interview tracker</Link>
          {job.sheet_url && <a href={job.sheet_url} target="_blank" rel="noreferrer"><Button>Open sheet</Button></a>}
          {job.sheet_url && can("editor") && <SheetSyncButton source={{ job_id: job.job_key }} />}
          {can("editor") && <Button onClick={() => setDialog("edit")}>Edit details</Button>}
          {can("admin") && <Button variant="ghost" className="text-bad" onClick={() => setDialog("delete")}>Delete</Button>}
        </>}
      />
      {!job.company && can("editor") && <div className="mb-6"><Note tone="warn">Set the company so this job counts in company stats.</Note></div>}
      {st && <Section title="Funnel"><FunnelStrip counts={countsOf(st.stages)} missing={missingOf(st.stages)} /></Section>}

      <Tabs value={tab} onChange={setTab} items={[
        { id: "candidates", label: "SP profiles" }, { id: "sharing", label: "Sharing batches" }, { id: "summary", label: "Stage summary" },
        { id: "priority", label: "Priority / status" }, { id: "buckets", label: "Buckets A–D" },
        { id: "remarks", label: "Shortlisting remarks" }, { id: "history", label: `History (${job.run_count})` },
      ]} />
      {tab === "candidates" && <Candidates jobId={job.job_id} />}
      {tab === "sharing" && <SharingBatches key={job.job_key} jobId={job.job_id} />}
      {tab === "summary" && st && <StageSummaryTable stages={st.stages} />}
      {tab === "priority" && st && <PriorityTables stages={st.stages} />}
      {tab === "buckets" && st && <BucketFunnelTable stages={st.stages} />}
      {tab === "remarks" && <ShortlistingRemarks key={job.job_key} job={job} />}
      {tab === "history" && <History jobId={job.job_id} />}

      <Dialog open={dialog === "edit"} onClose={() => setDialog("")} title="Edit job details"><EditDetails job={job} onClose={() => setDialog("")} /></Dialog>
      {dialog === "delete" && (
        <DeleteRecordDialog title={`Delete ${job.job_id}?`} label="Delete job" confirmation={job.job_id}
          path={"/api/v1/jobs/" + encodeURIComponent(job.job_id)}
          description="This deletes the job and its saved runs, candidate list, interviews, and outcomes."
          onClose={() => setDialog("")} onDeleted={() => navigate("/jobs")} />
      )}
    </>
  );
}

