# Hiring funnel

React app + FastAPI backend + MongoDB for placement hiring stats (TA → RS → SC → AS → SP).

```
frontend/   React app (what people use in the browser)
backend/    FastAPI API: reads the Google Sheets, calculates stats, stores everything in MongoDB
render.yaml Deploys both on Render
```

## What you need

- MongoDB Atlas (free cluster) connection string
- The Google service account key (the same `service_account.json` as before)
- The two lookup CSVs: `offline_attended_pool.csv` and `assessment_pool_main.csv`
  (you upload these from the Settings page after the first login)
- Python 3.12 and Node.js 20 or newer for running on your laptop

## Run on your laptop

### 1. Backend (terminal 1)

```bash
cd backend
python -m venv venv
source venv/Scripts/activate        # Mac / Linux: source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                # then open .env and fill it in
uvicorn app.main:app --reload --env-file .env
```

In `.env`, fill in at least:

| Name | What to put |
|---|---|
| `MONGODB_URI` | Your Atlas connection string |
| `MONGODB_DB` | `applicant_analytics_local` (keeps test data separate) |
| `JWT_SECRET` | Any long random text. Make one with `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | Your login. The account is created the first time the backend starts |
| `FRONTEND_ORIGINS` | `http://localhost:5173` |

For Google access, put `service_account.json` in the `backend` folder (easiest locally),
or paste the whole key into `GOOGLE_SERVICE_ACCOUNT_JSON` on one line.

Check: http://localhost:8000/health should show `"database": "ok"`.

### 2. React app (terminal 2)

```bash
cd frontend
npm install
cp .env.example .env                # VITE_API_URL=http://localhost:8000
npm run dev
```

Open http://localhost:5173 and log in with `ADMIN_EMAIL` / `ADMIN_PASSWORD`.

### 3. First steps in the app

1. **Settings → Lookup files:** upload the bucket and TR pool CSVs.
2. **Settings → Users:** add your team (viewer, editor or admin).
3. **New analysis:** enter Job ID, sheet link and company, wait for the preview, then **Save to database**.

## Deploy on Render

1. Put this whole folder in a GitHub repo. `.env`, `service_account.json` and `node_modules` are in `.gitignore`. Don't commit them.
2. In Render: **New → Blueprint**, pick the repo. It creates `hiring-funnel-api` and `hiring-funnel-web`.
3. Fill in the values it asks for:
   - API: `MONGODB_URI`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `GOOGLE_SERVICE_ACCOUNT_JSON` (whole key on one line), `FRONTEND_ORIGINS` (the web app's address).
   - Web: `VITE_API_URL` (the API's address).
   You only know the two addresses after the first deploy. Fill them in, then redeploy both.
   `JWT_SECRET` is generated for you.
4. In MongoDB Atlas → Network Access, allow `0.0.0.0/0` (Render's free plan has no fixed IP).
5. Open the web app, log in, and upload the two lookup CSVs on the Settings page.

Notes:
- The free API sleeps when unused; the first request after a while can take about a minute.
- After changing `VITE_API_URL`, redeploy the web app (it's built into the app at build time).

## Roles

| Role | Can |
|---|---|
| Viewer | See everything |
| Editor | + run and save analyses, edit and merge students, set company / role, mark conflicts as checked |
| Admin | + manage users, upload lookup files, delete jobs |

## How data is kept clean

- One student record per person, matched by mobile, email or user id.
- Two different mobile numbers are never merged automatically. The clash shows on **Identity conflicts**.
- Saving the same analysis twice stores it once. Saving a job again keeps the old run in its history.
- Fields edited by hand are marked "edited", and sheet saves don't overwrite them until you unlock them.
- The job sheet supplies TA, SP, and product data. Editors bulk upload RS, SC, and AS from the Job page using a CSV or pasted candidate rows. Sheet imports preserve those stages.

## Resume shortlisting

Open **Resume shortlisting** in the navigation, or **Shortlist resumes** from a
Job page. Paste a phone/resume-link list or upload a CSV with `phone` (or `mobile`),
`resume_link` (or `resume`), and an optional `name` column. Each run accepts up to
500 candidates and removes identical duplicate rows.

Enter must-have skills, with alternatives such as `Django or FastAPI`, and optional
good-to-have skills. You can also extract skills from a job description and review
them before running. The tool reads PDF, DOCX and text resumes from public links,
including Google Drive and Google Docs. It uses the extraction and ranking code
from [Resume Tool](https://github.com/puduri-vinay-kumar/resume-tool), pinned to the
revision documented in `backend/app/vendor/resume_tool/UPSTREAM.md`.

Results rank first by how many must-have skill groups match, then by the strength
of experience, project and listed-skill evidence. Progress and per-candidate errors
are stored in MongoDB; closing the page does not stop the run while the backend
is running. Completed runs stay available in Recent shortlists. CSV exports can
include everyone or just the configured top N. An interrupted server run is
reported as stopped after 30 minutes; create a new run to retry.

To update a job's RS stage, link its Job ID when creating the shortlist, select
candidates, choose P1/P2/P3, then **Review RS update** and **Confirm RS update**.
The preview shows existing values and skips candidates outside that job's TA list.
If another user changes a candidate meanwhile, refresh the preview before saving.
Viewers can read and export; editors and admins can run and apply shortlists.

All four steps work independently: **Resume analysis**, **GitHub analysis**,
**Rank candidates**, and **Map placement data**. Upload CSV/Excel files, paste
GitHub links (phones optional), or choose **Use these results / rerank** on a saved
run. Column mapping handles different input headers. Resume processing has
configurable download concurrency, technology engine, extra technologies,
project extraction, raw-text output and a seven-day extraction cache. Failed
runs can resume their saved input snapshot without repeating completed work.

Ranking weights can be adjusted for experience, projects, GitHub,
certifications and listed skills. Optional evidence priorities compute P1/P2/P3
with configurable technology coverage, matching-project thresholds and evidence
weights, preserving review flags when evidence is incomplete.

Advanced filters support AND/OR groups, exact list items, whole words,
substrings, exclusions, numeric ranges, empty checks and include/exclude lists
uploaded as CSV, Excel or text. Technology aliases and phone normalization are
configurable. Column selection and all active filters also apply to exports.
CSV/XLSX exports keep spreadsheet cells within their limits; JSON exports keep
full evidence. Exports include all matching rows across pages.

GitHub code analysis offers API, Git clone and API-with-clone-fallback modes,
repository budgets, exhaustive scans, fork exclusion, account blocking and
parallel request settings. Configure `GITHUB_TOKEN` or `GITHUB_TOKENS` (a JSON
array or comma-separated tokens) for authenticated requests. `TECH_CACHE_URL`
enables the upstream shared Postgres repository cache. All credentials stay on
the server.

Optional Gemini extraction and a separate shortlist review use `GEMINI_API_KEY`.
`GEMINI_MODEL`, `GEMINI_REVIEW_MODEL` and `GEMINI_MAX_CALLS` configure the model
and extraction budget. Nothing is sent until the corresponding option/button is
chosen. Text contact details are redacted; unreadable PDFs may be sent as files.
Rule-based extraction and skill rankings are preserved when Gemini fails.

Placement mapping reads **Competency Pool Main**, **Main**, and **Offline
Attended - Old Process** using a read-only service account session. Enter a sheet
link/ID or set `ASSESSMENT_SHEET_ID`. Share the sheet with the service account
already configured for hiring-funnel; upstream `ASSESSMENT_KEY_FILE` is also
supported. The mapping adds competency levels, TR statuses, bucket and coding
scores; relevant competency levels break ties between equal skill matches.

Install `backend/requirements-ocr.txt` to enable scanned-PDF OCR. It adds current
RapidOCR and ONNX Runtime; core extraction, section detection and matching keep
their deterministic rules. Core resume analysis needs no AI key.

Install the updated backend requirements and restart the backend before using
this feature. Resume links, extracted evidence and results contain candidate data
and are stored in MongoDB alongside existing hiring records.

## Tests

```bash
cd backend
pip install -r requirements-dev.txt
pytest -q
```
