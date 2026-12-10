import { useMutation } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { api } from "../api";
import { Button, Dialog, ErrorNote, Field, Select, cx } from "../components/ui";
import { useRefreshTracker, useRoundOptions } from "./common";
import { TRACKER, roundLabel, type Drive } from "./types";

type Drag = { from: number; to: number; input: "pointer" | "keyboard" };
type PointerDrag = { id: number; from: number; x: number; y: number; frame: number };

function targetAt(list: HTMLOListElement, y: number) {
  const bounds = list.getBoundingClientRect();
  const point = Math.max(bounds.top + 1, Math.min(bounds.bottom - 1, y));
  const rows = Array.from(list.children);
  const target = rows.findIndex((row) => row.getBoundingClientRect().bottom > point);
  return target === -1 ? rows.length - 1 : target;
}

export function RoundSequenceDialog({ drive, onClose }: { drive: Drive; onClose: () => void }) {
  const [rounds, setRounds] = useState(drive.rounds ?? []);
  const [choice, setChoice] = useState("");
  const [drag, setDrag] = useState<Drag | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const list = useRef<HTMLOListElement>(null);
  const pointer = useRef<PointerDrag | null>(null);
  const instructionsId = useId();
  const options = useRoundOptions();
  const refresh = useRefreshTracker();
  const save = useMutation({
    mutationFn: () => api(TRACKER + "/drives/" + encodeURIComponent(drive.job_id) + "/round-sequence", {
      method: "PUT", body: { rounds },
    }),
    onSuccess: () => { void refresh(); onClose(); },
  });
  const available = options.data?.filter((option) => !rounds.includes(option.id)) ?? [];
  const changed = JSON.stringify(rounds) !== JSON.stringify(drive.rounds);
  const editingOrder = drag !== null || save.isPending;
  useEffect(() => () => {
    if (pointer.current) cancelAnimationFrame(pointer.current.frame);
  }, []);

  function drop(from: number, to: number, handle: HTMLButtonElement) {
    setDrag(null);
    if (from === to) return;
    const next = [...rounds];
    const [round] = next.splice(from, 1);
    next.splice(to, 0, round);
    setRounds(next);
    setAnnouncement(roundLabel(round, options.data) + " moved to position " + (to + 1) + ".");
    requestAnimationFrame(() => handle.focus({ preventScroll: true }));
  }

  function startPointer(event: PointerEvent<HTMLButtonElement>, from: number) {
    if (editingOrder || !event.isPrimary || event.button !== 0) return;
    event.preventDefault();
    event.currentTarget.focus({ preventScroll: true });
    event.currentTarget.setPointerCapture(event.pointerId);
    const active = { id: event.pointerId, from, x: event.clientX, y: event.clientY, frame: 0 };
    pointer.current = active;
    setDrag({ from, to: from, input: "pointer" });

    function preview() {
      const element = list.current;
      if (!element || pointer.current !== active) return;
      const bounds = element.getBoundingClientRect();
      const inside = active.x >= bounds.left && active.x <= bounds.right && active.y >= bounds.top && active.y <= bounds.bottom;
      if (inside && active.y < bounds.top + 24) element.scrollTop -= 8;
      else if (inside && active.y > bounds.bottom - 24) element.scrollTop += 8;
      const to = inside ? targetAt(element, active.y) : from;
      setDrag((current) => current?.to === to ? current : { from, to, input: "pointer" });
      active.frame = requestAnimationFrame(preview);
    }

    active.frame = requestAnimationFrame(preview);
  }

  function finishPointer(event: PointerEvent<HTMLButtonElement>, commit: boolean) {
    const active = pointer.current;
    if (!active || active.id !== event.pointerId) return;
    cancelAnimationFrame(active.frame);
    pointer.current = null;
    const element = list.current;
    const bounds = element?.getBoundingClientRect();
    if (commit && element && bounds && event.clientX >= bounds.left && event.clientX <= bounds.right
        && event.clientY >= bounds.top && event.clientY <= bounds.bottom) {
      drop(active.from, targetAt(element, event.clientY), event.currentTarget);
    } else setDrag(null);
  }

  function reorderWithKeyboard(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    if (save.isPending || drag?.input === "pointer") return;
    const active = drag?.input === "keyboard" && drag.from === index ? drag : null;
    const label = roundLabel(rounds[index], options.data);
    if (event.key === " " || event.key === "Enter") {
      event.preventDefault();
      if (event.repeat) return;
      if (active) drop(index, active.to, event.currentTarget);
      else {
        setDrag({ from: index, to: index, input: "keyboard" });
        setAnnouncement(label + " picked up. Use the arrow keys to move it.");
      }
    } else if (active && event.key === "Escape") {
      event.preventDefault();
      setDrag(null);
      setAnnouncement("Reordering cancelled.");
    } else if (active && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
      event.preventDefault();
      const to = Math.max(0, Math.min(rounds.length - 1, active.to + (event.key === "ArrowUp" ? -1 : 1)));
      setDrag({ ...active, to });
      list.current?.children[to]?.scrollIntoView({ block: "nearest" });
      setAnnouncement(label + " at position " + (to + 1) + " of " + rounds.length + ".");
    }
  }

  return (
    <Dialog open title={"Configure rounds for " + drive.job_id} onClose={onClose}>
      <form className="space-y-4" onSubmit={(event) => {
        event.preventDefault();
        if (!editingOrder && changed && rounds.length) save.mutate();
      }}>
        <p className="text-sm text-muted">Drag the handles to reorder rounds.</p>
        <p id={instructionsId} className="sr-only">Press Space or Enter to pick up a round. Use the arrow keys to move it, then press Space or Enter to drop it. Press Escape to cancel.</p>
        <p className="sr-only" role="status">{announcement}</p>
        {rounds.length > 0 && (
          <ol ref={list} className="max-h-64 space-y-1 overflow-auto">
            {rounds.map((id, index) => {
              const label = roundLabel(id, options.data);
              const pickedUp = drag?.from === index;
              const target = drag?.to === index && !pickedUp;
              return (
                <li key={id} className={cx("relative flex min-h-11 items-center gap-2 rounded border border-line px-2 py-1",
                  pickedUp && "border-primary bg-sunken")}>
                  {target && drag && <span aria-hidden className={cx("pointer-events-none absolute inset-x-1 h-0.5 rounded bg-primary",
                    drag.from < index ? "bottom-0" : "top-0")} />}
                  <Button type="button" variant="ghost"
                    className={cx("h-9 w-9 shrink-0 touch-none select-none px-0 text-muted", pickedUp ? "cursor-grabbing" : "cursor-grab")}
                    aria-label={"Reorder " + label} aria-describedby={instructionsId} aria-pressed={pickedUp}
                    disabled={save.isPending || (drag !== null && !pickedUp)}
                    onPointerDown={(event) => startPointer(event, index)}
                    onPointerMove={(event) => {
                      const active = pointer.current;
                      if (active?.id === event.pointerId) {
                        active.x = event.clientX;
                        active.y = event.clientY;
                      }
                    }}
                    onPointerUp={(event) => finishPointer(event, true)}
                    onPointerCancel={(event) => finishPointer(event, false)}
                    onLostPointerCapture={(event) => finishPointer(event, false)}
                    onKeyDown={(event) => reorderWithKeyboard(event, index)}
                    onBlur={() => {
                      if (pickedUp && drag?.input === "keyboard") {
                        setDrag(null);
                        setAnnouncement("Reordering cancelled.");
                      }
                    }}>
                    <span aria-hidden className="grid grid-cols-2 gap-0.5">
                      {Array.from({ length: 6 }, (_, dot) => <span key={dot} className="h-0.5 w-0.5 rounded-full bg-current" />)}
                    </span>
                  </Button>
                  <span className="flex-1 text-sm">{index + 1}. {label}</span>
                  <Button type="button" variant="ghost" className="px-2 py-1 text-bad" aria-label={"Remove " + label}
                    disabled={editingOrder} onClick={() => setRounds(rounds.filter((round) => round !== id))}>Remove</Button>
                </li>
              );
            })}
          </ol>
        )}
        <div className="flex items-end gap-2">
          <Field className="min-w-0 flex-1" label="Standard round">
            <Select value={choice} onChange={(event) => setChoice(event.target.value)} disabled={editingOrder || !available.length}>
              <option value="">Choose a round</option>
              {available.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
            </Select>
          </Field>
          <Button type="button" disabled={editingOrder || !choice} onClick={() => {
            setRounds([...rounds, choice]);
            setChoice("");
          }}>Add round</Button>
        </div>
        {options.error && <ErrorNote error={options.error} />}
        {save.error && <ErrorNote error={save.error} />}
        <div className="flex justify-end gap-2">
          <Button type="button" disabled={save.isPending} onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={editingOrder || !rounds.length || !changed}>
            {save.isPending ? "Saving…" : "Save round order"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
