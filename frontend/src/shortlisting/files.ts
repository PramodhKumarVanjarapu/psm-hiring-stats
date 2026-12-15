import { API_URL, ApiError, tokenStore } from "../api";
import { BASE, type ResultQuery } from "./types";

export async function downloadResults(id: string, kind: string, query: ResultQuery) {
  const response = await fetch(`${API_URL}${BASE}/${id}/export/${kind}`, {
    method: "POST", headers: { Authorization: `Bearer ${tokenStore.get() || ""}`, "Content-Type": "application/json" },
    body: JSON.stringify(query),
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new ApiError(response.status, typeof detail.detail === "string" ? detail.detail : "Could not export these results.");
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `resume-shortlist-${id}.${kind}`;
  anchor.click();
  URL.revokeObjectURL(url);
}
