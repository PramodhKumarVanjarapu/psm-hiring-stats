import { useMutation } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { Button, Empty, ErrorNote, Input, Note, cx } from "../components/ui";
import { useRefreshTracker, useRoundOptions } from "./common";
import {
  RESULTS, TRACKER_PATH, resultLabel, roundLabel, todayIST,
  type Attempt, type DriveApplication, type FinalOutcome,
} from "./types";

const ROUND_STATUSES = ["Scheduled", ...RESULTS, "No-show", "Postponed", "Cancelled"] as const;
const FINAL_STATUSES: FinalOutcome[] = ["Pending", "Hired", "Not hired"];
type RoundStatus = typeof ROUND_STATUSES[number];
type Draft = { app: DriveApplication; rounds: Record<string, RoundStatus>; final_outcome?: FinalOutcome };
type RowResult = { application_id: string; status: number; error?: string };

function roundStatus(attempt: Attempt): RoundStatus {
  if (attempt.attendance !== "Attended") return attempt.attendance;
  return resultLabel(attempt.result ?? "Result pending");
}

function implicitOutcome(app: DriveApplication, rounds: Draft["rounds"]) {
  const changedCurrent = app.current_attempt && rounds[app.current_attempt.id];
  if (!app.decision && changedCurrent) return changedCurrent === "Rejected" ? "Not hired" : "Pending";
  return app.final_outcome;
}

function roundOrder(sequence: string[], app: DriveApplication) {
  return [...new Set([...sequence, ...Object.keys(app.rounds)])];
}

function pillTone(value: string) {
  if (["Selected", "Hired"].includes(value)) return "bg-good-bg text-good";
  if (["Rejected", "No-show", "Cancelled", "Not hired"].includes(value)) return "bg-bad-bg text-bad";
  if (["Result pending", "On hold", "Postponed", "Attendance unrecorded"].includes(value)) return "bg-warn-bg text-warn";
  return "bg-sunken text-muted";
}

function StatusCell<T extends string>({ value, options, text, label, disabled, unsaved, onChange, allowed }: {
  value: T; options: readonly T[]; text?: (value: T) => string; label: string; disabled: boolean;
  unsaved?: boolean; onChange?: (value: T) => void; allowed?: (value: T) => boolean;
}) {
  const display = text ? text(value) : value;
  const pill = cx("block w-full rounded-full border px-2.5 py-0.5 text-sm font-medium",
    pillTone(display), unsaved ? "border-warn" : "border-transparent");
  if (!onChange) return <span className={pill}>{display}</span>;
  return (
    <select className={cx(pill, "disabled:cursor-not-allowed")} aria-label={label} value={value} disabled={disabled}
      onChange={(event) => onChange(event.target.value as T)}>
      {options.map((option) => (
        <option key={option} value={option} className="bg-surface text-ink" disabled={allowed && !allowed(option)}>
          {text ? text(option) : option}
        </option>
      ))}
    </select>
  );
}

const cell = "border-b border-r border-line px-2 py-1.5 last:border-r-0";

export function ApplicationGrid({ rows, sequence, path, outcomeFilter, editable, onSchedule, onDelete }: {
  rows: DriveApplication[];
  sequence: string[];
  path: string;
  outcomeFilter: FinalOutcome | "";
  editable: boolean;
  onSchedule: (app: DriveApplication) => void;
  onDelete: (app: DriveApplication) => void;
}) {
  const [search, setSearch] = useState("");
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [errors, setErrors] = useState<Record<string, RowResult>>({});
  const [message, setMessage] = useState("");
  const refresh = useRefreshTracker();
  const options = useRoundOptions();
  const changed = Object.values(drafts);
  const hasDrafts = changed.length > 0;
  useEffect(() => {
    if (!hasDrafts) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [hasDrafts]);

  const save = useMutation({
    mutationFn: () => api<{ items: RowResult[] }>(path, {
      method: "PUT",
      body: { items: changed.map(({ app, rounds, final_outcome }) => ({
        application_id: app.id, revision: app.revision, final_outcome,
        rounds: Object.entries(rounds).map(([attempt_id, status]) => ({ attempt_id, status })),
      })) },
    }),
    onSuccess: async ({ items }) => {
      await refresh();
      const failed = items.filter((item) => item.status !== 200);
      setErrors(Object.fromEntries(failed.map((item) => [item.application_id, item])));
      setDrafts((current) => {
        const remaining = { ...current };
        for (const item of items) {
          if (item.status === 200) delete remaining[item.application_id];
        }
        return remaining;
      });
      setMessage((items.length - failed.length) + " saved" + (failed.length ? " · " + failed.length + " need attention" : ""));
    },
  });

  function clearRowError(id: string) {
    setErrors((current) => {
      const remaining = { ...current };
      delete remaining[id];
      return remaining;
    });
  }

  function changeRow(app: DriveApplication, update: (draft: Draft) => Draft) {
    clearRowError(app.id);
    setMessage("");
    setDrafts((current) => {
      const draft = update(current[app.id] ?? { app, rounds: {} });
      const changes = { ...current };
      if (draft.final_outcome !== undefined || Object.keys(draft.rounds).length) changes[app.id] = draft;
      else delete changes[app.id];
      return changes;
    });
  }

  function changeRound(app: DriveApplication, round: string, status: RoundStatus) {
    changeRow(app, (base) => {
      const edits = { ...base.rounds };
      const attempt = base.app.rounds[round];
      if (status === "Rejected") {
        const order = roundOrder(sequence, base.app);
        for (const later of order.slice(order.indexOf(round) + 1)) {
          const laterAttempt = base.app.rounds[later];
          if (laterAttempt) delete edits[laterAttempt.id];
        }
        return { ...base, rounds: { ...edits, [attempt.id]: status }, final_outcome: undefined };
      }
      if (roundStatus(attempt) === status) delete edits[attempt.id];
      else edits[attempt.id] = status;
      return { ...base, rounds: edits };
    });
  }

  function reloadRow(id: string) {
    clearRowError(id);
    setDrafts((current) => {
      const remaining = { ...current };
      delete remaining[id];
      return remaining;
    });
    void refresh();
  }

  const existing = new Set(rows.map((row) => row.id));
  const allRows = rows.concat(changed.filter(({ app }) => !existing.has(app.id)).map(({ app }) => app));
  const rounds = [...new Set([...sequence, ...allRows.flatMap((app) => Object.keys(app.rounds ?? {}))])];
  const text = search.trim().toLowerCase();
  const visible = allRows.filter((app) => (
    (!outcomeFilter || app.final_outcome === outcomeFilter || drafts[app.id]) &&
    (!text || [app.name, app.student_id, app.mobile].some((value) => value?.toLowerCase().includes(text)))
  ));
  const today = todayIST();

  return (
    <>
      {allRows.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
          <Input type="search" className="max-w-64" aria-label="Search applications" placeholder="Name, student ID or mobile"
            value={search} onChange={(event) => setSearch(event.target.value)} />
          {editable && (
            <div className="flex flex-wrap items-center gap-2">
              {hasDrafts && <span className="text-sm text-muted">{changed.length} unsaved {changed.length === 1 ? "row" : "rows"}</span>}
              <Button type="button" disabled={!hasDrafts || save.isPending} onClick={() => {
                setDrafts({});
                setErrors({});
                setMessage("");
                save.reset();
              }}>Discard changes</Button>
              <Button type="button" variant="primary" disabled={!hasDrafts || save.isPending} onClick={() => {
                setMessage("");
                save.mutate();
              }}>{save.isPending ? "Saving…" : "Save changes"}</Button>
            </div>
          )}
        </div>
      )}
      {save.error && <div className="mb-3"><ErrorNote error={save.error} /></div>}
      {message && <div className="mb-3" role="status"><Note tone={Object.keys(errors).length ? "warn" : "good"}>{message}</Note></div>}
      {!visible.length ? <Empty title={text || outcomeFilter ? "No matching applications" : "No applications yet"} /> : (
        <div className="max-h-[66vh] overflow-auto rounded-lg border border-line bg-surface">
          <table className="w-full border-separate border-spacing-0 text-left text-sm" aria-label="Applications">
            <thead className="sticky top-0 z-10 bg-sunken">
              <tr className="whitespace-nowrap text-xs">
                {["Product", "Full Name", "Mobile Number", ...rounds.map((round) => roundLabel(round, options.data)), "Final Status",
                  ...(editable ? ["Actions"] : [])].map((label, index) => (
                    <th key={index} scope="col" className={cx(cell, "py-2 font-semibold")}>{label}</th>
                  ))}
              </tr>
            </thead>
            <tbody>
              {visible.map((app) => {
                const draft = drafts[app.id];
                const error = errors[app.id];
                const missing = !existing.has(app.id);
                const stale = !!draft && app.revision !== draft.app.revision && !save.isPending;
                const reload = missing || stale || error?.status === 409 || error?.status === 404;
                const disabled = save.isPending || reload;
                const feedback = error?.error ?? (missing ? "This application was removed." : stale ? "This row changed while you were editing." : null);
                const order = roundOrder(sequence, app);
                const rejectedIndex = order.findIndex((round) => draft?.rounds[app.rounds[round]?.id] === "Rejected");
                const resetting = rejectedIndex !== -1;
                const cleared = resetting ? order.slice(rejectedIndex + 1) : [];
                const savedRejection = order.find((round, index) => app.rounds[round]?.result === "Rejected" &&
                  (app.final_outcome !== "Not hired" || order.slice(index + 1).some((later) => !!app.rounds[later])));
                const finalStatus = resetting ? "Not hired" : draft?.final_outcome ?? implicitOutcome(app, draft?.rounds ?? {});
                return (
                  <tr key={app.id} className={cx("align-top [&:last-child>*]:border-b-0", feedback && "bg-bad-bg")}>
                    <td className={cx(cell, "max-w-44 break-words text-muted")}>{app.product}</td>
                    <th scope="row" className={cx(cell, "min-w-36 font-normal")}>
                      <Link className="font-medium text-primary hover:underline"
                        to={TRACKER_PATH + "/students/" + encodeURIComponent(app.student_id)}>{app.name}</Link>
                      {feedback && <div className="mt-1 text-xs text-bad" role="alert">{feedback}</div>}
                      {cleared.some((round) => app.rounds[round]) &&
                        <div className="mt-1 text-xs text-muted">Later rounds will be cleared on save.</div>}
                      {reload && <Button type="button" variant="ghost" className="px-0 py-1 text-xs" disabled={save.isPending}
                        onClick={() => reloadRow(app.id)}>Reload row</Button>}
                    </th>
                    <td className={cx(cell, "num whitespace-nowrap")}>{app.mobile ?? "—"}</td>
                    {rounds.map((round) => {
                      const attempt = app.rounds?.[round];
                      if (!attempt || cleared.includes(round)) {
                        return <td key={round} className={cx(cell, "min-w-39 text-center text-faint")}>—</td>;
                      }
                      const value = draft?.rounds[attempt.id] ?? roundStatus(attempt);
                      return (
                        <td key={round} className={cx(cell, "min-w-39 whitespace-nowrap")}>
                          <StatusCell value={value} options={ROUND_STATUSES}
                            text={(option) => option === "Scheduled" && attempt.display_attendance === "Attendance unrecorded"
                              ? "Attendance unrecorded" : option}
                            label={roundLabel(round, options.data) + " for " + app.name} disabled={disabled}
                            unsaved={draft?.rounds[attempt.id] !== undefined}
                            allowed={(option) => {
                              if (option === "Scheduled") return attempt.is_current || attempt.attendance === "Scheduled";
                              return attempt.scheduled_date <= today || ["Cancelled", "Postponed"].includes(option);
                            }}
                            onChange={editable ? (next) => changeRound(app, round, next) : undefined} />
                        </td>
                      );
                    })}
                    <td className={cx(cell, "min-w-28 whitespace-nowrap")}>
                      <StatusCell value={finalStatus} options={FINAL_STATUSES} label={"Final status for " + app.name}
                        disabled={disabled || resetting} unsaved={finalStatus !== app.final_outcome}
                        allowed={(option) => option !== "Pending" || !!app.current_attempt}
                        onChange={editable ? (next) => changeRow(app, (base) => ({
                          ...base, final_outcome: next === implicitOutcome(base.app, base.rounds) ? undefined : next,
                        })) : undefined} />
                    </td>
                    {editable && (
                      <td className={cx(cell, "whitespace-nowrap")}>
                        {savedRejection && !draft && <Button type="button" variant="ghost" disabled={disabled}
                          className="px-2 py-0.5" onClick={() => changeRound(app, savedRejection, "Rejected")}>Apply rejection</Button>}
                        {app.schedulable_rounds.length > 0 && <Button type="button" variant="ghost" disabled={disabled || !!draft}
                          className="px-2 py-0.5" onClick={() => onSchedule(app)}>Schedule</Button>}
                        <Button type="button" variant="ghost" className="px-2 py-0.5 text-bad" disabled={disabled || !!draft}
                          aria-label={"Delete application for " + app.name} onClick={() => onDelete(app)}>Delete</Button>
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
