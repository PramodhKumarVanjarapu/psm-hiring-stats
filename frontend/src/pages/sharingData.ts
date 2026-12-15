import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { ManualStage } from "../types";

type Screening = {
  outcome: string | null;
  at?: string | null;
  by?: string | null;
  from_batch?: number;
  reused_at?: string;
  reused_by?: string;
};
export type Origin = "existing" | "new" | "unknown";
type Member = {
  student_id: string;
  name: string;
  ta_origin: Origin;
  screening: Partial<Record<ManualStage, Screening>>;
  history: (Screening & { stage: ManualStage })[];
  shared: string | null;
  shared_on?: string;
};
export type Batch = {
  id: string;
  number: number;
  status: "draft" | "confirmed";
  baseline?: boolean;
  shared_on?: string | null;
  confirmed_by?: string | null;
  remarks?: string;
  members: Member[];
  considered: Partial<Record<Origin, number>>;
  shared: Partial<Record<Origin, number>>;
};
export type SharingData = {
  batches: Batch[];
  next_batch_number: number;
  pending_sp: { student_id: string; name: string; priority: string; batch_number?: number | null }[];
  shared_total: number;
  sp_without_ta: number;
};

export function useSharingBatches(jobId: string) {
  return useQuery({
    queryKey: ["sharing-batches", jobId],
    queryFn: () => api<SharingData>(`/api/v1/jobs/${encodeURIComponent(jobId)}/sharing-batches`),
  });
}

export function batchOption(batch: Batch) {
  return `${batch.number}:${batch.id}`;
}

export function batchDestination(value: string) {
  if (!value) return undefined;
  if (value === "new") return { mode: "new" };
  const separator = value.indexOf(":");
  return { mode: "append", number: Number(value.slice(0, separator)), batch_id: value.slice(separator + 1) };
}
