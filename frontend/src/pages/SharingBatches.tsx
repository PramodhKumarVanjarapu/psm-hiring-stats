import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { DeleteRecordDialog } from "../components/DeleteRecord";
import { Button, Empty, ErrorNote, Field, Input, Loading, Note, Select, Table, Td } from "../components/ui";
import { date, num } from "../format";
import { todayIST } from "../interviews/types";
import { MANUAL_STAGES, type ManualStage } from "../types";
import { StageUploadDialog } from "./StageUploadDialog";
import { useSharingBatches, type Batch, type Origin, type SharingData } from "./sharingData";

const originLabels: Record<Origin, string> = { existing: "Existing TA", new: "New TA", unknown: "TA unknown" };

export function SharingBatches({ jobId }: { jobId: string }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const data = useSharingBatches(jobId);
  const [selected, setSelected] = useState<string>();
  const [upload, setUpload] = useState(false);
  const start = useMutation({
    mutationFn: () => api<Batch>(`/api/v1/jobs/${encodeURIComponent(jobId)}/sharing-batches`, {
      method: "POST", query: { new_batch: true },
    }),
    onSuccess: async (batch) => {
      setSelected(batch.id);
      await qc.invalidateQueries();
    },
  });
  if (data.isLoading) return <Loading />;
  if (data.error) return <ErrorNote error={data.error} />;
  const report = data.data!;
  const latest = report.batches[report.batches.length - 1];
  const batch = report.batches.find((item) => item.id === selected) ?? latest;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        {batch && <Field label="Batch">
          <Select value={batch.id} onChange={(event) => setSelected(event.target.value)}>
            {report.batches.map((item) => (
              <option key={item.id} value={item.id}>Batch {item.number}{item.status === "draft" ? " · Draft" : ""}</option>
            ))}
          </Select>
        </Field>}
        <p className="text-sm text-muted">{num(report.shared_total)} unique profiles shared</p>
        {can("editor") && <div className="flex flex-wrap gap-2">
          <Button type="button" disabled={start.isPending} onClick={() => setUpload(true)}>Upload candidates or stage results</Button>
          <Button type="button" variant="primary" disabled={start.isPending} onClick={() => start.mutate()}>
            {start.isPending ? "Creating…" : `Start Batch ${report.next_batch_number}`}
          </Button>
        </div>}
      </div>
      {start.error && <ErrorNote error={start.error} />}
      {report.sp_without_ta > 0 && (
        <Note tone="warn">{num(report.sp_without_ta)} SP rows need matching TA applications before they can be confirmed.</Note>
      )}
      {batch ? <BatchDetails key={batch.id} jobId={jobId} batch={batch} report={report} />
        : <Empty title="No sharing batches yet" />}
      {upload && <StageUploadDialog jobId={jobId} batch={batch} onClose={() => setUpload(false)} />}
    </div>
  );
}

function BatchDetails({ jobId, batch, report }: { jobId: string; batch: Batch; report: SharingData }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const [rows, setRows] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [marked, setMarked] = useState<string[]>([]);
  const [shareDate, setShareDate] = useState(todayIST);
  const [remarks, setRemarks] = useState("");
  const path = `/api/v1/jobs/${encodeURIComponent(jobId)}/sharing-batches/${batch.number}`;
  const batchQuery = { batch_id: batch.id };
  const editable = can("editor");
  const pending = new Set(report.pending_sp.filter((profile) => profile.batch_number == null || profile.batch_number === batch.number)
    .map((profile) => profile.student_id));
  const ready = batch.members.filter((member) => pending.has(member.student_id));
  const readyIds = new Set(ready.map((member) => member.student_id));
  const selected = marked.filter((id) => readyIds.has(id));
  const add = useMutation({
    mutationFn: (text: string | null) => api<{ matched: number; added: number }>(path + "/candidates", {
      method: "POST", query: batchQuery, body: { text },
    }),
    onSuccess: async (_, text) => { if (text) setRows(""); await qc.invalidateQueries(); },
  });
  const reuse = useMutation({
    mutationFn: (student_id: string) => api<{ reused: number }>(path + "/reuse", {
      method: "POST", query: batchQuery, body: { student_id },
    }),
    onSuccess: () => qc.invalidateQueries(),
  });
  const confirm = useMutation({
    mutationFn: () => api<Batch>(path + "/confirm", {
      method: "POST", query: batchQuery, body: { student_ids: selected, shared_on: shareDate, remarks },
    }),
    onSuccess: () => qc.invalidateQueries(),
  });
  const busy = add.isPending || reuse.isPending || confirm.isPending;
  const error = add.error || reuse.error || confirm.error;
  const earlier = report.batches.filter((item) => item.number < batch.number);
  const reusable = new Map<string, Set<ManualStage>>();
  for (const previous of earlier) {
    for (const member of previous.members) {
      const stages = reusable.get(member.student_id) ?? new Set<ManualStage>();
      for (const stage of MANUAL_STAGES) if (member.screening[stage]?.outcome) stages.add(stage);
      reusable.set(member.student_id, stages);
    }
  }
  const groups: Origin[] = batch.considered.unknown ? ["existing", "new", "unknown"] : ["existing", "new"];
  return (
    <>
      {batch.status === "confirmed" && <p className="text-sm text-muted">
        {batch.baseline ? "Initial shared profiles imported from the sheet."
          : `Shared ${batch.shared_on} · Confirmed by ${batch.confirmed_by}`}
      </p>}
      {batch.remarks && <p className="whitespace-pre-wrap text-sm">{batch.remarks}</p>}
      <Table head={["TA source", "Considered", "Stage results recorded", "Shared"]}>
        {groups.map((origin) => (
          <tr key={origin}>
            <Td>{originLabels[origin]}</Td><Td num>{num(batch.considered[origin] ?? 0)}</Td>
            <Td num>{num(batch.members.filter((member) => member.ta_origin === origin &&
              MANUAL_STAGES.some((stage) => !!member.screening[stage]?.outcome)).length)}</Td>
            <Td num>{num(batch.shared[origin] ?? 0)}</Td>
          </tr>
        ))}
      </Table>
      {editable && (
        <div className="space-y-3">
          <Field label="Candidates being considered" hint="Paste mobile numbers or student IDs from this job’s TA list, one per line.">
            <textarea className="w-full rounded-md border border-line bg-surface px-3 py-2 text-sm"
              rows={3} value={rows} disabled={busy} onChange={(event) => setRows(event.target.value)} />
          </Field>
          <div className="flex flex-wrap gap-2">
            <Button type="button" disabled={busy || !rows.trim()} onClick={() => add.mutate(rows)}>Add candidates</Button>
            <Button type="button" disabled={busy || pending.size <= ready.length}
              onClick={() => add.mutate(null)}>Add pending SP matches</Button>
            {batch.status === "draft" && (
              <Button type="button" variant="danger" disabled={busy} onClick={() => setDeleting(true)}>Delete draft</Button>
            )}
          </div>
          <p className="text-sm text-muted">Stage results are optional. Upload SP candidates and confirm who was shared.</p>
          {add.data && <p className="text-sm text-muted" role="status">{num(add.data.matched)} matched · {num(add.data.added)} added</p>}
        </div>
      )}
      {deleting && (
        <DeleteRecordDialog title={`Delete draft Batch ${batch.number}?`} label="Delete draft" path={path} batchId={batch.id}
          description="This removes the draft and its batch history. Pending SP matches become available to other batches. Job profiles and their stage statuses are kept."
          onClose={() => setDeleting(false)} onDeleted={() => setDeleting(false)} />
      )}
      {error && <ErrorNote error={error} />}
      {batch.members.length ? (
        <Table head={["Candidate", "TA source", ...MANUAL_STAGES, "Stage history", "Sharing"]}>
          {batch.members.map((member) => {
            const canReuse = MANUAL_STAGES.some((stage) => reusable.get(member.student_id)?.has(stage) && !member.screening[stage]);
            return (
              <tr key={member.student_id}>
                <Td>{member.name}</Td>
                <Td>{originLabels[member.ta_origin]}</Td>
                {MANUAL_STAGES.map((stage) => {
                  const result = member.screening[stage];
                  return <Td key={stage}>{result?.outcome ?? "—"}{result?.from_batch && (
                    <div className="text-xs text-muted">From Batch {result.from_batch}</div>
                  )}</Td>;
                })}
                <Td>
                  {member.history.length > 0 && <details>
                    <summary className="cursor-pointer">View history</summary>
                    <ul className="space-y-1 pt-2 text-xs">
                      {member.history.map((entry, index) => <li key={index}>
                        {entry.stage} · {entry.outcome ?? "Status removed"}
                        {entry.from_batch && ` · Reused from Batch ${entry.from_batch}`}
                        {entry.reused_by || entry.by ? ` · ${entry.reused_by || entry.by}` : ""}
                        {entry.reused_at || entry.at ? ` · ${date(entry.reused_at || entry.at, true)}` : ""}
                      </li>)}
                    </ul>
                  </details>}
                  {editable && canReuse && <Button type="button" variant="ghost" disabled={busy}
                    onClick={() => reuse.mutate(member.student_id)}>Reuse earlier results</Button>}
                </Td>
                <Td>{member.shared ? (member.shared_on ? `Shared ${member.shared_on}` : "Shared") : editable && pending.has(member.student_id) ? (
                  <label className="flex items-center gap-2">
                    <input type="checkbox" checked={selected.includes(member.student_id)} disabled={busy}
                      aria-label={`Confirm sharing for ${member.name}`}
                      onChange={(event) => setMarked(event.target.checked
                        ? [...selected, member.student_id] : selected.filter((id) => id !== member.student_id))} />
                    Pending SP
                  </label>
                ) : "Not shared"}</Td>
              </tr>
            );
          })}
        </Table>
      ) : <Empty title="No candidates in this batch" />}
      {editable && ready.length > 0 && (
        <div className="space-y-3">
          {batch.status === "draft" && <Field label="Batch remarks (optional)">
            <Input value={remarks} maxLength={2000} disabled={busy} onChange={(event) => setRemarks(event.target.value)} />
          </Field>}
          <div className="flex flex-wrap items-end gap-3">
            <Field label="Sharing date (IST)">
              <Input type="date" value={shareDate} max={todayIST()} onChange={(event) => setShareDate(event.target.value)} disabled={busy} />
            </Field>
            <Button type="button" disabled={busy} onClick={() => setMarked(ready.map((member) => member.student_id))}>Select all SP matches</Button>
            <Button type="button" variant="primary" disabled={busy || !selected.length || !shareDate} onClick={() => confirm.mutate()}>
              Confirm shared profiles{selected.length ? ` (${selected.length})` : ""}
            </Button>
          </div>
        </div>
      )}
      {editable && !ready.length && <Note>Sync the sheet after updating SP, then add the SP matches to this draft.</Note>}
    </>
  );
}
