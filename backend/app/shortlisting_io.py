"""Input, filtering and lossless exports using the bundled resume-tool engines."""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import re

import pandas as pd

from .normalize import norm_mobile
from .shortlisting_models import ResultQuery
from .vendor.resume_tool import app as extractor, candidate_ranker, profile_filter, sheet_cells, xlsx_export

csv.field_size_limit(5_000_000)
RESERVED = {"_id", "shortlist_id", "full_data"}


def json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, default=str).encode("utf-8")


def pack(value) -> bytes:
    return gzip.compress(json_bytes(value))


def unpack(value):
    return json.loads(gzip.decompress(value))


def row_key(row: dict, index: int = 0) -> str:
    return hashlib.sha256(json_bytes([index, row.get("phone", ""), row.get("resume_link", ""),
                                     row.get("github_profile", "")])).hexdigest()[:24]


def read_rows(text: str) -> pd.DataFrame:
    text = text.lstrip("\ufeff").strip()
    if not text:
        raise ValueError("Paste candidates or upload a file.")
    first = text.splitlines()[0]
    try:
        frame = pd.read_csv(io.StringIO(text), sep="\t" if "\t" in first else ",",
                            dtype=str, keep_default_na=False)
    except Exception as exc:
        raise ValueError("Could not read the table. Check its headers, quotes and separators.") from exc
    frame.columns = [str(column).strip() for column in frame.columns]
    if frame.columns.duplicated().any():
        raise ValueError("Each table column needs a unique name.")
    if not 1 <= len(frame) <= 500:
        raise ValueError("Enter between 1 and 500 candidate rows.")
    return frame


def parse_input(body) -> dict:
    """Create analysis inputs from resumes, GitHub links, or an extracted-results table."""
    from .shortlisting import parse_candidates
    if body.input_type == "resumes" and not any(body.columns.values()):
        parsed = parse_candidates(body.text)
        for i, row in enumerate(parsed["candidates"]):
            row["row_id"] = row_key(row, i)
        parsed["columns"] = ["phone", "resume_link", "name"]
        return parsed
    if body.input_type == "github" and not any(body.columns.values()):
        first = next((line for line in body.text.splitlines() if line.strip()), "")
        tokens = [re.sub(r"[^a-z0-9]", "", cell.lower()) for cell in re.split(r"[,\t]", first)]
        has_header = any(token in {"github", "githubprofile", "githublink", "githuburl"} for token in tokens)
        if not has_header:
            entries = extractor.parse_github_lines(body.text)
            if not 1 <= len(entries) <= 500:
                raise ValueError("Enter between 1 and 500 GitHub profiles.")
            rows = []
            for item in extractor.github_items(entries):
                row = dict(item.row)
                row["phone"] = norm_mobile(row["phone"]) or row["phone"]
                row["row_id"] = row_key(row, len(rows))
                rows.append(row)
            return {"candidates": rows, "duplicates": 0, "columns": ["phone", "github_profile"]}
    frame = read_rows(body.text)
    aliases = {
        "phone": {"phone", "mobile", "phonenumber", "mobilenumber", "contactnumber"},
        "resume_link": {"resume", "resumelink", "resumeurl", "cv", "cvlink"},
        "github_profile": {"github", "githubprofile", "githublink", "githuburl"},
        "name": {"name", "fullname", "candidatename", "studentname"},
    }
    columns = list(frame.columns)
    rename = {}
    for target, names in aliases.items():
        source = body.columns.get(target)
        if source and source not in columns:
            raise ValueError(f"Column '{source}' is not in this file.")
        source = source or next((col for col in columns if re.sub(r"[^a-z0-9]", "", col.lower()) in names), None)
        if source and source != target:
            if target in columns:
                raise ValueError(f"The file already has a '{target}' column. Map that column or rename the duplicate.")
            rename[source] = target
    if len(rename) != len(set(rename.values())):
        raise ValueError("Map each identity field to a different column.")
    frame = frame.rename(columns=rename)
    if body.input_type == "resumes":
        if not {"phone", "resume_link"} <= set(frame.columns):
            raise ValueError("Map the phone and resume-link columns.")
        canonical = frame.reindex(columns=["phone", "resume_link", "name"], fill_value="")
        parsed = parse_candidates(canonical.to_csv(index=False))
        for i, row in enumerate(parsed["candidates"]):
            row["row_id"] = row_key(row, i)
        return {**parsed, "columns": columns}
    if body.input_type == "github" and "github_profile" not in frame:
        raise ValueError("Map a GitHub profile column.")
    if body.input_type == "results" and not any(col in frame for col in ("phone", "github_profile", "resume_link")):
        raise ValueError("The results table needs a phone, GitHub profile or resume-link column.")
    rows = []
    for record in frame.to_dict("records"):
        row = {key: value for key, value in record.items() if key not in RESERVED and not key.startswith("_")}
        row["phone"] = norm_mobile(row.get("phone")) or row.get("phone", "")
        row.setdefault("name", "")
        row.setdefault("resume_link", "")
        row["status"] = row.get("status") or "ok"
        row["row_id"] = row_key(row, len(rows))
        if body.input_type == "github":
            item = extractor.github_items([(row["phone"], row.get("github_profile", ""))])[0]
            row.update(item.row)
        rows.append(row)
    return {"candidates": rows, "duplicates": 0, "columns": columns}


def full_rows(db, sid: str) -> list[dict]:
    rows = []
    for doc in db.resume_shortlist_results.find({"shortlist_id": sid}):
        row = unpack(doc["full_data"]) if doc.get("full_data") else {key: value for key, value in doc.items() if key not in RESERVED}
        row.setdefault("row_id", row_key(row, len(rows)))
        rows.append(row)
    return rows


def number(value, default=501):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def query_rows(rows: list[dict], doc: dict, body: ResultQuery) -> dict:
    columns = list(dict.fromkeys(key for row in rows for key in row if key not in RESERVED))
    # Keep a consistent, useful column order while preserving every imported column.
    preferred = ["rank", "final_rank", "priority_rank", "name", "phone", "score", "must_have_matched", "priority",
                 "technology_match_percentage", "evidence_score", "technologies", "resume_link", "github_profile"]
    columns = [col for col in preferred if col in columns] + [col for col in columns if col not in preferred]
    frame = pd.DataFrame(rows, columns=columns).astype(object).fillna("")
    specs = []
    resolver = None
    for spec in body.filters:
        values = spec.model_dump(exclude={"technology_aliases"})
        if spec.technology_aliases and (spec.column.startswith("tech_") or spec.column in {"technologies", "github_tech_stack", "unrecognized_technologies"}):
            if resolver is None:
                from .vendor.resume_tool.technology_matcher import TechnologyMatcher
                resolver = profile_filter.alias_resolver(TechnologyMatcher())
            values["values"] = [resolver(value) for value in values["values"]]
        specs.append(profile_filter.FilterSpec(**values))
    filtered = profile_filter.apply_filters(frame, specs, body.combine)
    frame = filtered.frame
    if body.search:
        search = body.search.casefold()
        frame = frame[frame.apply(lambda row: any(search in str(value).casefold() for value in row), axis=1)]
    selected = frame.to_dict("records")
    if body.top_only:
        selected = [row for row in selected if number(row.get("rank")) <= doc.get("top_n", 20)]
    if body.reviewed_only:
        selected = [row for row in selected if number(row.get("final_rank")) <= doc.get("review_wanted", 0)]
    selected.sort(key=lambda row: (str(row.get("phone", "")),) if body.sort == "phone" else
                  (number(row.get(body.sort)), str(row.get("phone", ""))))
    chosen = body.columns or columns
    unknown = set(chosen) - set(columns)
    if unknown and rows:
        raise ValueError("Unknown result columns: " + ", ".join(sorted(unknown)))
    if not body.include_diagnostics:
        chosen = [col for col in chosen if col not in {*extractor.DIAGNOSTIC_COLUMNS, *extractor.TAIL_COLUMNS, *extractor.EVIDENCE_COLUMNS}]
    if not body.include_raw:
        chosen = [col for col in chosen if col not in {"raw_text", "preamble", *extractor.SECTION_KEYS}]
    return {"rows": selected, "columns": chosen, "available_columns": columns,
            "ignored": filtered.ignored, "notes": filtered.notes,
            "per_filter": [{"description": label, "matched": count} for label, count in filtered.per_filter]}


def export_rows(rows: list[dict], columns: list[str], kind: str, excel_phone: bool = False) -> tuple[bytes, str]:
    if kind == "json":
        return json_bytes([{col: row.get(col, "") for col in columns} for row in rows]), "application/json"
    frame = pd.DataFrame([{col: row.get(col, "") for col in columns} for row in rows], columns=columns)
    if kind == "xlsx":
        return xlsx_export.dataframe_to_xlsx(sheet_cells.fit_frame(frame)), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    # Protect spreadsheet readers while keeping optional Excel-safe phone formatting.
    for col in frame.columns:
        frame[col] = frame[col].map(lambda value: "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")) else value)
    if excel_phone and "phone" in frame:
        frame["phone"] = frame["phone"].map(extractor.excel_safe_phone)
    return extractor.to_csv_bytes(sheet_cells.fit_frame(frame)), "text/csv"
