import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { Button, Dialog, ErrorNote, Field, Input } from "./ui";

interface DeleteRecordProps {
  path: string;
  label: string;
  description: string;
  pendingLabel?: string;
  confirmation?: string;
  revision?: number;
  batchId?: string;
  onClose: () => void;
  onDeleted: () => void;
}

export function DeleteConfirmation({ path, label, description, confirmation, revision, batchId, onClose, onDeleted, pendingLabel = "Deleting…" }: DeleteRecordProps) {
  const client = useQueryClient();
  const [typed, setTyped] = useState("");
  const deletion = useMutation({
    mutationFn: () => api(path, { method: "DELETE", query: { confirm: true, revision, batch_id: batchId } }),
    onSuccess: () => {
      client.removeQueries({ type: "inactive" });
      onDeleted();
      void client.invalidateQueries();
    },
  });
  const ready = confirmation === undefined || typed.trim() === confirmation;
  return (
    <form className="space-y-4" onSubmit={(event) => {
      event.preventDefault();
      if (ready && !deletion.isPending) deletion.mutate();
    }}>
      <p>{description}</p>
      {confirmation !== undefined && (
        <Field label={"Type " + confirmation + " to confirm"}>
          <Input value={typed} onChange={(event) => setTyped(event.target.value)} />
        </Field>
      )}
      {deletion.error && <ErrorNote error={deletion.error} />}
      <div className="flex justify-end gap-2">
        <Button type="button" onClick={onClose} disabled={deletion.isPending}>Cancel</Button>
        <Button type="submit" variant="danger" disabled={!ready || deletion.isPending}>
          {deletion.isPending ? pendingLabel : label}
        </Button>
      </div>
    </form>
  );
}

export function DeleteRecordDialog({ title, ...props }: DeleteRecordProps & { title: string }) {
  return (
    <Dialog open onClose={props.onClose} title={title}>
      <DeleteConfirmation {...props} />
    </Dialog>
  );
}
