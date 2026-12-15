import { useMutation } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api } from "../api";
import { Button, ErrorNote, Field, Input, Select } from "../components/ui";
import { area, BASE, labels, type FilterSpec } from "./types";

const conditions: Record<string, string> = {
  contains: "Contains", not_contains: "Does not contain", in_list: "Is one of a list", not_in_list: "Is not in a list",
  is_empty: "Is empty", not_empty: "Is not empty", num_ge: "Number is at least", num_le: "Number is at most",
  num_eq: "Number equals", num_between: "Number is between",
};

function FilterRow({ filter, columns, onChange, onRemove }: { filter: FilterSpec; columns: string[]; onChange: (filter: FilterSpec) => void; onRemove: () => void }) {
  const [text, setText] = useState(filter.values.join("\n"));
  const [file, setFile] = useState<File | null>(null);
  const [fileColumn, setFileColumn] = useState("");
  const [header, setHeader] = useState(true);
  const upload = useMutation({
    mutationFn: ({ file, column, hasHeader }: { file: File; column: string; hasHeader: boolean }) => {
      const form = new FormData(); form.set("file", file); form.set("has_header", String(hasHeader)); if (column) form.set("column", column);
      return api<{ values: string[]; columns: string[]; column: string }>(BASE + "/filter-list", { method: "POST", form });
    },
    onSuccess: (data) => { setText(data.values.join("\n")); onChange({ ...filter, values: data.values }); },
  });
  const isList = ["in_list", "not_in_list"].includes(filter.logic);
  const isText = ["contains", "not_contains"].includes(filter.logic);
  const isNumber = filter.logic.startsWith("num_");
  return <div className="space-y-3 rounded-md border border-line p-4">
    <div className="grid items-end gap-3 sm:grid-cols-[1fr_1fr_auto]">
      <Field label="Filter column"><Select value={filter.column} onChange={(e) => onChange({ ...filter, column: e.target.value })}>{columns.map((column) => <option key={column} value={column}>{labels[column] || column.replaceAll("_", " ")}</option>)}</Select></Field>
      <Field label="Condition"><Select value={filter.logic} onChange={(e) => onChange({ ...filter, logic: e.target.value })}>{Object.entries(conditions).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</Select></Field>
      <Button type="button" onClick={onRemove}>Remove filter</Button>
    </div>
    {(isList || isText) && <Field label={isList ? "Values" : "Keywords"} hint={isList ? "One value per line; names containing commas stay together." : "Separate technologies or words with commas, semicolons or new lines."}>
      <textarea className={area} rows={3} value={text} onChange={(e) => {
        const raw = e.target.value; setText(raw);
        onChange({ ...filter, values: (isList ? raw.split("\n") : raw.split(/[,;\n]+/)).map((value) => value.trim()).filter(Boolean) });
      }} />
    </Field>}
    {isText && <div className="grid gap-3 sm:grid-cols-2"><Field label="Keyword match"><Select value={filter.match} onChange={(e) => onChange({ ...filter, match: e.target.value })}><option value="item">Whole list item (Java ≠ JavaScript)</option><option value="word">Whole word</option><option value="substring">Text anywhere</option></Select></Field>
      <Field label="Combine keywords"><Select value={filter.combine} onChange={(e) => onChange({ ...filter, combine: e.target.value })}><option value="OR">OR / any</option><option value="AND">AND / all</option></Select></Field></div>}
    {(isText || isList) && <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={filter.technology_aliases} onChange={(e) => onChange({ ...filter, technology_aliases: e.target.checked })} />Understand technology aliases (NodeJS = Node.js)</label>}
    {isNumber && <div className="grid gap-3 sm:grid-cols-2"><Field label={filter.logic === "num_between" ? "Minimum" : "Number"}><Input type="number" value={filter.low ?? ""} onChange={(e) => onChange({ ...filter, low: e.target.value === "" ? null : Number(e.target.value) })} /></Field>
      {filter.logic === "num_between" && <Field label="Maximum"><Input type="number" value={filter.high ?? ""} onChange={(e) => onChange({ ...filter, high: e.target.value === "" ? null : Number(e.target.value) })} /></Field>}</div>}
    {isList && <>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={filter.phone_mode} onChange={(e) => onChange({ ...filter, phone_mode: e.target.checked })} />Compare phone numbers using their last 10 digits</label>
      <details><summary className="cursor-pointer text-sm text-primary">Load values from CSV, Excel or text</summary><div className="mt-3 space-y-3">
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={header} onChange={(e) => { setHeader(e.target.checked); if (file) upload.mutate({ file, column: fileColumn, hasHeader: e.target.checked }); }} />First row is a header</label>
        <input aria-label="Filter value list file" className="block w-full text-sm" type="file" accept=".csv,.xlsx,.xlsm,.txt" onChange={(e) => { const chosen = e.target.files?.[0]; if (chosen) { setFile(chosen); setFileColumn(""); upload.mutate({ file: chosen, column: "", hasHeader: header }); } }} />
        {!!upload.data?.columns.length && <Field label="List file column"><Select value={fileColumn || upload.data.column} onChange={(e) => { setFileColumn(e.target.value); if (file) upload.mutate({ file, column: e.target.value, hasHeader: header }); }}>{upload.data.columns.map((column) => <option key={column}>{column}</option>)}</Select></Field>}
        {upload.error && <ErrorNote error={upload.error} />}
      </div></details>
    </>}
  </div>;
}

export function Filters({ columns, filters, setFilters, combine, setCombine }: {
  columns: string[]; filters: FilterSpec[]; setFilters: (filters: FilterSpec[]) => void; combine: "AND" | "OR"; setCombine: (value: "AND" | "OR") => void;
}) {
  const nextId = useRef(1);
  return <details className="mb-4 rounded-lg border border-line bg-surface p-4">
    <summary className="cursor-pointer text-sm font-semibold">Advanced filters ({filters.length})</summary>
    <div className="mt-4 space-y-4">
      <Field label="Combine filters"><Select value={combine} onChange={(e) => setCombine(e.target.value as "AND" | "OR")}><option value="AND">Every filter must match (AND)</option><option value="OR">Any filter may match (OR)</option></Select></Field>
      {filters.map((filter) => <FilterRow key={filter.id} filter={filter} columns={columns} onChange={(next) => setFilters(filters.map((old) => old.id === next.id ? next : old))} onRemove={() => setFilters(filters.filter((old) => old.id !== filter.id))} />)}
      <div className="flex gap-2"><Button type="button" disabled={!columns.length || filters.length >= 30} onClick={() => setFilters([...filters, { id: nextId.current++, column: columns.includes("technologies") ? "technologies" : columns[0], logic: "contains", values: [], match: "item", combine: "OR", low: null, high: null, phone_mode: false, technology_aliases: true }])}>Add filter</Button><Button type="button" disabled={!filters.length} onClick={() => setFilters([])}>Clear all filters</Button></div>
    </div>
  </details>;
}
