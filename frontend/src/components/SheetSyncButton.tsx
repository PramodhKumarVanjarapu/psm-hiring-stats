import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import type { Analysis, AnalysisSyncSource } from "../types";
import { Button, ErrorNote } from "./ui";

export function SheetSyncButton({ source, label = "Sync from sheet" }: { source: AnalysisSyncSource; label?: string }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const path = "analysis_id" in source
    ? `/api/v1/analyses/${encodeURIComponent(source.analysis_id)}/sync`
    : `/api/v1/jobs/${encodeURIComponent(source.job_id)}/sync`;
  const sync = useMutation({
    mutationFn: () => api<Analysis>(path, { method: "POST" }),
    onSuccess: (next) => {
      qc.setQueryData(["analysis", next.id], next);
      void qc.invalidateQueries({ queryKey: ["analyses"] });
      nav(`/analyses/${next.id}`);
    },
  });
  return (
    <>
      <Button type="button" disabled={sync.isPending} onClick={() => sync.mutate()}>
        {sync.isPending ? "Starting sync…" : label}
      </Button>
      {sync.error && <div className="basis-full"><ErrorNote error={sync.error} /></div>}
    </>
  );
}
