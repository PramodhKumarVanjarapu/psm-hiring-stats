import { ApiError } from "../api";
import { ErrorNote, Field, Select } from "../components/ui";
import { batchOption, useSharingBatches } from "./sharingData";

export function BatchPicker({ jobId, value, onChange, disabled }: {
  jobId: string; value: string; onChange: (value: string) => void; disabled: boolean;
}) {
  const batches = useSharingBatches(jobId);
  const missingJob = batches.error instanceof ApiError && batches.error.status === 404;
  return (
    <>
      <Field label="Upload to batch">
        <Select value={value} onChange={(event) => onChange(event.target.value)} disabled={disabled}>
          <option value="">Choose where to put this upload</option>
          <option value="new">Create new batch</option>
          {batches.data?.batches.map((batch) => (
            <option key={batch.id} value={batchOption(batch)}>
              Append to Batch {batch.number}{batch.status === "draft" ? " · Draft" : ""}
            </option>
          ))}
        </Select>
      </Field>
      {batches.error && !missingJob && <ErrorNote error={batches.error} />}
    </>
  );
}
