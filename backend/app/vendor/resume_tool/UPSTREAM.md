# Resume Tool

Source: https://github.com/puduri-vinay-kumar/resume-tool

Pinned revision: `662aa3d3a3f2a3aed4c3b5cbac4a320bad4284cc`.

The runtime modules and technology dictionaries are bundled here so deployment
does not download or execute a moving GitHub branch. The original authors retain
ownership of their code. No credentials, resume data, results, caches, or upstream
test fixtures are included.

Local adaptations:

- Flat internal imports are package-relative to avoid collisions with FastAPI's `app`.
- The unused Streamlit path insertion is removed.
- `app.process_resume` accepts an optional `download_fn` argument. The native API
  supplies a downloader that checks public destinations on each redirect, limits
  download size and retries transient failures. The extraction rules are unchanged.

The FastAPI integration calls the extraction and ranking functions directly.
It does not run the upstream Streamlit interface. GitHub analysis is optional,
uses a server-side `GITHUB_TOKEN`, and writes its usual local repository cache.
The native interface exposes independent resume, GitHub, ranking and placement
steps. It also supports advanced profile filters, custom evidence weights,
P1/P2/P3 ranking thresholds, CSV/XLSX/full JSON exports, Gemini extraction and
shortlist review, saved-result inputs and resumable progress. Credentials stay
on the backend. Placement mapping can reuse hiring-funnel's service account
with a read-only Sheets session, or the upstream assessment key-file settings.

Full result rows and seven-day extraction checkpoints are gzip-compressed in
MongoDB. On-screen and spreadsheet cells are bounded, while JSON downloads read
the original full result rows. The integration does not deserialize user input
with pickle.

Additional compatibility adaptation: `pdf_ocr.py` accepts both legacy
`rapidocr_onnxruntime` outputs and the current `rapidocr` output object (`boxes`,
`txts`, `scores`), retaining the same confidence filter and reading-order logic.
The legacy package excludes Python 3.13+; current RapidOCR is installed through
`requirements-ocr.txt`. See the [RapidOCR installation guide](https://rapidai.github.io/RapidOCRDocs/main/en/install_usage/rapidocr/install/).
