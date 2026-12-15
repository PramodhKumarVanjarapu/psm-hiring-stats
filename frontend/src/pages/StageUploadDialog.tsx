import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { Button, Dialog, ErrorNote, Field, Input, Note, Select, Table, Td } from "../components/ui";
import { MANUAL_STAGES, STAGE_LABELS, STAGE_NAMES, type ManualStage } from "../types";
import { BatchPicker } from "./BatchPicker";
import { batchDestination, batchOption, type Batch } from "./sharingData";

type StageUploadPreview = {
  items: {
    line: number;
    identity: string;
    name: string | null;
    product?: string | null;
    previous: string | null;
    value: string | null;
    outcome: "ready" | "skipped" | "error";
    message: string;
  }[];
  errors: number;
  ready: number;
  preview_token: string;
  upload_id?: string | null;
};

const MAX_UPLOAD = 1_000_000;
const UPLOAD_STAGES = ["TA", ...MANUAL_STAGES, "SP"] as const;
type UploadStage = "TA" | ManualStage | "SP";

export function StageUploadDialog({ jobId, batch, onClose }: { jobId: string; batch?: Batch; onClose: () => void }) {
  const qc = useQueryClient();
  const [stage, setStage] = useState<UploadStage>("RS");
  const [defaultStatus, setDefaultStatus] = useState("");
  const [text, setText] = useState("");
  const [fileError, setFileError] = useState<Error | null>(null);
  const [reading, setReading] = useState(false);
  const [destination, setDestination] = useState(batch ? batchOption(batch) : "");
  const path = `/api/v1/jobs/${encodeURIComponent(jobId)}/stage-upload`;
  const body = { stage, text, default_status: defaultStatus || null, batch_destination: batchDestination(destination) };
  const preview = useMutation({
    mutationFn: () => api<StageUploadPreview>(path, { method: "POST", body }),
  });
  const save = useMutation({
    mutationFn: ({ preview_token, upload_id }: StageUploadPreview) =>
      api<{ updated: number; batch_number?: number }>(path, { method: "POST", body: { ...body, preview_token, upload_id } }),
    onSuccess: async () => {
      preview.reset();
      await qc.invalidateQueries();
    },
  });
  const busy = reading || preview.isPending || save.isPending;
  const tooLarge = text.length > MAX_UPLOAD;
  const addingTA = stage === "TA";
  const addingSP = stage === "SP";
  const outcome = preview.data;
  const reset = () => {
    preview.reset();
    save.reset();
    setFileError(null);
  };
  const loadFile = async (file: File) => {
    reset();
    setText("");
    if (file.size > MAX_UPLOAD) {
      setFileError(new Error("Use a file of 1 MB or less."));
      return;
    }
    setReading(true);
    try {
      setText(await file.text());
    } catch {
      setFileError(new Error("The file could not be opened. Choose a CSV or paste the rows."));
    } finally {
      setReading(false);
    }
  };

  return (
    <Dialog open onClose={() => { if (!busy) onClose(); }}
      title="Upload candidates or stage results" wide>
      <div className="space-y-4">
        <BatchPicker jobId={jobId} value={destination} disabled={busy}
          onChange={(value) => { setDestination(value); reset(); }} />
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Stage">
            <Select value={stage} disabled={busy} onChange={(event) => {
              setStage(event.target.value as UploadStage);
              setDefaultStatus("");
              reset();
            }}>
              {UPLOAD_STAGES.map((value) => <option key={value} value={value}>{value} · {STAGE_NAMES[value]}</option>)}
            </Select>
          </Field>
          {!addingTA && <Field label={addingSP ? "Default SP priority" : "Default status"}>
            <Select value={defaultStatus} disabled={busy} onChange={(event) => { setDefaultStatus(event.target.value); reset(); }}>
              <option value="">{addingSP ? "Use the row priority if provided" : "Use the status in each row"}</option>
              {STAGE_LABELS[stage]?.map((value) => <option key={value}>{value}</option>)}
              {!addingSP && <option value="Clear">Clear stage</option>}
            </Select>
          </Field>}
        </div>
        <Field label="Upload a CSV or TSV file">
          <Input type="file" accept=".csv,.tsv,text/csv,text/tab-separated-values" disabled={busy}
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) void loadFile(file);
              event.target.value = "";
            }} />
        </Field>
        <Field label="Candidate rows" hint={addingTA
          ? "Paste mobile numbers or student IDs, one per line, for existing students. For new students, upload or paste rows with Mobile Number and Name columns."
          : addingSP
            ? "Paste mobile numbers or student IDs, one per line. Names and products come from the job’s TA records. A Priority column is optional."
            : "Paste mobile numbers or student IDs, one per line, and choose a default status. To set a status per row, include a Status column. Use Clear to remove a stage value."}>
          <textarea className="w-full rounded-md border border-line bg-surface px-3 py-2 text-sm"
            rows={5} value={text} disabled={busy} onChange={(event) => { setText(event.target.value); reset(); }} />
        </Field>
        {!addingTA && <p className="text-sm text-muted">Only candidates in this job’s TA list are eligible.</p>}
        {fileError && <ErrorNote error={fileError} />}
        {tooLarge && <Note tone="warn">Use up to 1 MB of candidate rows.</Note>}
        {(preview.error || save.error) && <ErrorNote error={preview.error || save.error} />}
        {outcome && (
          <div className="space-y-2">
            <p className="text-sm text-muted" role="status">
              {outcome.ready} ready · {outcome.errors} with errors · {outcome.items.length - outcome.errors - outcome.ready} skipped
            </p>
            <div className="max-h-52 overflow-auto">
              <Table head={["Line", "Candidate", ...(addingSP ? ["Product", "Priority"] : ["Status"]), "Check"]}>
                {outcome.items.map((item) => (
                  <tr key={item.line}>
                    <Td>{item.line}</Td>
                    <Td>{item.name || item.identity || "—"}</Td>
                    {addingSP && <Td>{item.product || "—"}</Td>}
                    <Td>{item.outcome === "error" || !item.name ? "—" : item.previous && item.previous !== item.value
                      ? item.previous + " → " + (item.value ?? "Clear") : item.value ?? "Clear"}</Td>
                    <Td className={item.outcome === "error" ? "text-bad" : "text-muted"}>{item.message}</Td>
                  </tr>
                ))}
              </Table>
            </div>
          </div>
        )}
        {save.data && <Note tone="good">{addingTA || addingSP ? "Added" : "Updated"} {save.data.updated} {save.data.updated === 1 ? "candidate" : "candidates"} in {stage}
          {save.data.batch_number ? ` for Batch ${save.data.batch_number}` : ""}.{addingSP && " Confirm shared profiles in Sharing batches."}</Note>}
        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" onClick={onClose} disabled={busy}>{save.data ? "Done" : "Cancel"}</Button>
          <Button type="button" disabled={busy || tooLarge || !text.trim() || !destination} onClick={() => {
            save.reset();
            preview.mutate();
          }}>
            {preview.isPending ? "Checking…" : "Check candidates"}
          </Button>
          <Button type="button" variant="primary" disabled={busy || !outcome?.ready || !!outcome.errors}
            onClick={() => { if (outcome) save.mutate(outcome); }}>
            {save.isPending ? "Applying…" : "Apply updates"}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
