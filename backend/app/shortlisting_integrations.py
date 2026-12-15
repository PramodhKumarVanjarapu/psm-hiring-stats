"""Server-side credentials and read-only placement-sheet access for resume tools."""
from __future__ import annotations

import json
import os
import re

from .analysis.sheets import _key_info, service_account_email
from .vendor.resume_tool import app as extractor, assessment_sheet, gemini_fallback, github_enricher, pdf_ocr


def github_tokens() -> dict[str, str]:
    raw = os.environ.get("GITHUB_TOKENS", "").strip()
    try:
        configured = json.loads(raw) if raw.startswith("[") else [value.strip() for value in re.split(r"[,\n]", raw) if value.strip()]
    except ValueError:
        configured = []
    return extractor._github_tokens({"GITHUB_TOKENS": configured}, "")


def gemini_client(max_calls: int = 500):
    client = gemini_fallback.from_environment()
    if client is not None:
        client.max_calls = min(client.max_calls, max_calls)
    return client


def placement_available() -> bool:
    return bool(assessment_sheet.settings() or service_account_email())


def config() -> dict:
    import importlib.util
    from .shortlisting import MAX_CANDIDATES
    return {
        "github_available": bool(github_tokens()), "git_available": github_enricher.git_available(),
        "gemini_available": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "gemini_model": os.environ.get("GEMINI_MODEL") or gemini_fallback.DEFAULT_MODEL,
        "gemini_review_model": os.environ.get("GEMINI_REVIEW_MODEL") or gemini_fallback.REVIEW_MODEL,
        "placement_available": placement_available(), "placement_sheet": os.environ.get("ASSESSMENT_SHEET_ID", ""),
        "service_account_email": service_account_email(), "ocr_available": pdf_ocr.available(),
        "flashtext_available": importlib.util.find_spec("flashtext") is not None,
        "shared_cache_available": bool(os.environ.get("TECH_CACHE_URL")),
        "max_candidates": MAX_CANDIDATES,
    }


def sheet_id(value: str) -> str:
    value = value.strip() or os.environ.get("ASSESSMENT_SHEET_ID", "").strip()
    match = re.search(r"docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]+)", value)
    identity = match.group(1) if match else value
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", identity):
        raise ValueError("Enter the placement Google Sheet link or configure ASSESSMENT_SHEET_ID.")
    return identity


def load_placement(value: str = "") -> dict:
    """Read the upstream three tabs using a read-only service account session."""
    identity = sheet_id(value)
    explicit = assessment_sheet.settings()
    if explicit:
        return assessment_sheet.load(identity, explicit[1])
    import gspread
    from google.oauth2.service_account import Credentials
    credentials = Credentials.from_service_account_info(_key_info(), scopes=[
        "https://www.googleapis.com/auth/spreadsheets.readonly"])
    client = gspread.authorize(credentials)
    book = client.open_by_key(identity)
    tabs = [assessment_sheet.COMPETENCY_TAB, assessment_sheet.MAIN_TAB, assessment_sheet.OLD_TAB]
    data = book.values_batch_get([f"'{name}'" for name in tabs])
    values = [part.get("values", []) for part in data.get("valueRanges", [])]
    if len(values) != 3:
        raise assessment_sheet.SheetError("The placement sheet must contain all three configured tabs.")
    return assessment_sheet.parse(*values)
