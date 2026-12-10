import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { Button, Dialog, ErrorNote, Field, Input, Note, Select, Table, Td } from "../components/ui";
import { MANUAL_STAGES, STAGE_LABELS, STAGE_NAMES, type ManualStage } from "../types";

type StageUploadPreview = {
  items: {
    line: number;
    identity: string;
    name: string | null;
    previous: string | null;
    value: string | null;
    outcome: "ready" | "skipped" | "error";
    message: string;
  }[];
  errors: number;
  ready: number;
  preview_token: string;
};

const MAX_UPLOAD = 1_000_000;

export function StageUploadDialog({ jobId, onClose }: { jobId: string; onClose: () => void }) {
  const qc = useQueryClient();
  const [stage, setStage] = useState<ManualStage>("RS");
  const [defaultStatus, setDefaultStatus] = useState("");
  const [text, setText] = useState("");
  const [fileError, setFileError] = useState<Error | null>(null);
  const [reading, setReading] = useState(false);
  const path = `/api/v1/jobs/${encodeURIComponent(jobId)}/stage-upload`;
  const body = { stage, text, default_status: defaultStatus || null };
  const preview = useMutation({
    mutationFn: () => api<StageUploadPreview>(path, { method: "POST", body }),
  });
  const save = useMutation({
    mutationFn: (preview_token: string) => api<{ updated: number }>(path, { method: "POST", body: { ...body, preview_token } }),
    onSuccess: async () => {
      preview.reset();
      await qc.invalidateQueries();
    },
  });
  const busy = reading || preview.isPending || save.isPending;
  const tooLarge = text.length > MAX_UPLOAD;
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
    <Dialog open onClose={() => { if (!busy) onClose(); }} title="Bulk upload stage" wide>
      <div className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Stage">
            <Select value={stage} disabled={busy} onChange={(event) => {
              setStage(event.target.value as ManualStage);
              setDefaultStatus("");
              reset();
            }}>
              {MANUAL_STAGES.map((value) => <option key={value} value={value}>{value} · {STAGE_NAMES[value]}</option>)}
            </Select>
          </Field>
          <Field label="Default status">
            <Select value={defaultStatus} disabled={busy} onChange={(event) => { setDefaultStatus(event.target.value); reset(); }}>
              <option value="">Use the status in each row</option>
              {STAGE_LABELS[stage]?.map((value) => <option key={value}>{value}</option>)}
              <option value="Clear">Clear stage</option>
            </Select>
          </Field>
        </div>
        <Field label="Upload a CSV or TSV file">
          <Input type="file" accept=".csv,.tsv,text/csv,text/tab-separated-values" disabled={busy}
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) void loadFile(file);
              event.target.value = "";
            }} />
        </Field>
        <Field label="Candidate rows" hint="Paste mobile numbers or student IDs, one per line, and choose a default status. To set a status per row, include a Status column. Use Clear to remove a stage value.">
          <textarea className="w-full rounded-md border border-line bg-surface px-3 py-2 text-sm"
            rows={5} value={text} disabled={busy} onChange={(event) => { setText(event.target.value); reset(); }} />
        </Field>
        <p className="text-sm text-muted">Only candidates in this job’s TA list are eligible.</p>
        {fileError && <ErrorNote error={fileError} />}
        {tooLarge && <Note tone="warn">Use up to 1 MB of candidate rows.</Note>}
        {(preview.error || save.error) && <ErrorNote error={preview.error || save.error} />}
        {outcome && (
          <div className="space-y-2">
            <p className="text-sm text-muted" role="status">
              {outcome.ready} ready · {outcome.errors} with errors · {outcome.items.length - outcome.errors - outcome.ready} skipped
            </p>
            <div className="max-h-52 overflow-auto">
              <Table head={["Line", "Candidate", "Status", "Check"]}>
                {outcome.items.map((item) => (
                  <tr key={item.line}>
                    <Td>{item.line}</Td>
                    <Td>{item.name || item.identity || "—"}</Td>
                    <Td>{item.outcome === "error" || !item.name ? "—" : item.previous && item.previous !== item.value
                      ? item.previous + " → " + (item.value ?? "Clear") : item.value ?? "Clear"}</Td>
                    <Td className={item.outcome === "error" ? "text-bad" : "text-muted"}>{item.message}</Td>
                  </tr>
                ))}
              </Table>
            </div>
          </div>
        )}
        {save.data && <Note tone="good">Updated {save.data.updated} {save.data.updated === 1 ? "candidate" : "candidates"} in {stage}.</Note>}
        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" onClick={onClose} disabled={busy}>{save.data ? "Done" : "Cancel"}</Button>
          <Button type="button" disabled={busy || tooLarge || !text.trim()} onClick={() => {
            save.reset();
            preview.mutate();
          }}>
            {preview.isPending ? "Checking…" : "Check candidates"}
          </Button>
          <Button type="button" variant="primary" disabled={busy || !outcome?.ready || !!outcome.errors}
            onClick={() => { if (outcome) save.mutate(outcome.preview_token); }}>
            {save.isPending ? "Applying…" : "Apply updates"}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
