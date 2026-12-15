# OCR Pipeline for Historical Periodicals: Architecture Documentation

## Project Overview

**Purpose**: Full-text OCR of historical print periodicals using the Mistral OCR API, pinned to OCR 4 (`mistral-ocr-4-1`), with a Tesseract cross-check for hallucination detection

**Version**: 3.0.0

**Institution**: BBF | Research Library for the History of Education in Berlin

---

## System Architecture

### Components

```

ocr-zeitschriften-mistral-public/
├── data/
│   ├── input/              # Source files (PDF, JPG, PNG) - not versioned
│   ├── output/             # OCR results (.md, .txt, .json)
│   ├── tracking/           # SQLite database + temporary PDF chunks
│   └── crosscheck/         # Tesseract cross-check reports + cleaned texts
├── docs/
│   ├── ARCHITECTURE.md     # This file (system architecture)
│   └── LLM_WORKFLOW.md     # API workflow & post-processing
├── notebooks/
│   ├── ocr_pipeline.ipynb  # Main processing notebook (4 cells)
│   ├── tesseract_crosscheck.ipynb  # Hallucination check (4 cells)
│   ├── utils.py            # Helper functions
│   └── crosscheck.py       # Cross-check logic
├── .env                    # API keys (not versioned)
├── .env.template           # Template for .env
├── .gitignore
├── LICENSE
├── CITATION.cff
└── requirements.txt

```

### Data Flow

```
[Input Files: PDF/JPG/PNG]
        │
        ▼
[File Discovery] ─────────────────────────────┐
        │                                      │
        ▼                                      │
[Large PDF?] ─── Yes ──► [Split into parts: max. 45 MB / 500 pages]
        │                         │
        No                        │
        │◄────────────────────────┘
        ▼
[Encode as Base64 data URI (no upload to the Files API)]
        │
        ▼
[Mistral OCR API: client.ocr.process()]
        │
        ▼
[Response: pages[] with .markdown, .confidence_scores, .blocks]
        │
        ▼
[Combine pages → Full Markdown]
        │
        ▼
[Extract Metadata + API Confidence + Heuristic Score]
        │
        ▼
[Save: .md + .txt + _metadata.json
       + _blocks.json / _confidence.json (optional sidecars)]
        │
        ▼
[Update SQLite Tracking DB]
```

---

## Technology Stack

### Core Dependencies

- **Mistral AI SDK**: `mistralai>=2.7.0` (OCR API; v2 import path `mistralai.client`)
- **PDF Handling**: `PyMuPDF` (fitz) for splitting large PDFs
- **Data Management**: `sqlite3` (stdlib)
- **Environment**: `python-dotenv`
- **Logging**: Python `logging` stdlib

### API Configuration

```python
# Model (pinned — no "-latest" alias, so a corpus is never processed
# with silently changing model versions)
MODEL = "mistral-ocr-4-1"

# Rate Limiting (configurable via .env)
DELAY_SECONDS = 2.0      # Delay between API calls
MAX_RETRIES = 5          # Retry attempts on failure
TIMEOUT_SECONDS = 120    # API timeout

# OCR 4 features (configurable via .env)
OCR_CONFIDENCE_GRANULARITY = "page"   # page | word | none
OCR_INCLUDE_BLOCKS = False            # layout blocks with bounding boxes
```

### API Workflow

The pipeline uses Mistral's dedicated OCR API (not the Chat API):

```python
import base64
from mistralai.client import Mistral  # SDK v2 import path

client = Mistral(api_key=MISTRAL_API_KEY)

# 1. Encode the PDF (no client.files.upload(): the Files API keeps files
#    until they are deleted, and Zero Data Retention does not cover it)
data_uri = "data:application/pdf;base64," + base64.b64encode(file_bytes).decode()

# 2. Process with OCR API (OCR 4 features)
response = client.ocr.process(
    model="mistral-ocr-4-1",
    document={"type": "document_url", "document_url": data_uri},
    include_image_base64=True,
    confidence_scores_granularity="page",  # 'page', 'word' or None
    include_blocks=False                   # True: layout blocks + bboxes
)

# 3. Extract results
for page in response.pages:
    markdown_text = page.markdown
    page_index = page.index
    scores = page.confidence_scores   # average/minimum per page (OCR 4)
    blocks = page.blocks              # typed blocks with bboxes (OCR 4)
```

---

## Data Model

### Input Formats

| Format | Handling |
|--------|----------|
| PDF | Base64 Data-URI (`document_url`) → OCR |
| JPG/JPEG/PNG | Base64 Data-URI (`image_url`) → OCR |

### PDF Splitting

Large PDFs are automatically split to avoid API limits:

| Trigger | Threshold |
|---------|-----------|
| File size | > 45 MB (API limit: 50 MB) |
| Page count | > 1000 pages |

**Part size**: at most 500 pages and 45 MB. The first cut is estimated from the average page size; parts that are still too large are halved. A single page over 50 MB raises an error.

**Tracking ids**: parts are named after their pages, e.g. `{name}_p0001-0120`. A file counts as processed when the completed parts cover all of its pages; otherwise only the missing pages are split and processed. Ids from versions up to 2.1.0 (`{name}_chunk{k}`, always 500 pages) are still understood.

**Storage**: `data/tracking/pdf_chunks/` (temporary, cleaned up after processing)

### Output Formats

#### 1. Markdown (.md)

Combined output from all pages with page separators:

```markdown
# Seite 1

[OCR content from page 1...]

---

# Seite 2

[OCR content from page 2...]

---
```

#### 2. Plain Text (.txt)

Same content with Markdown syntax removed.

#### 3. Metadata JSON (_metadata.json)

```json
{
  "zeitschrift": "Periodical Title",
  "ausgabe": "Jahrgang 5, Heft 3",
  "artikel": ["Article 1", "Article 2"],
  "autoren": ["Author Name"],
  "fussnoten_anzahl": 12,
  "tabellen_anzahl": 2,
  "word_count": 5432,
  "total_pages": 24,
  "model": "mistral-ocr-4-1",
  "api_confidence": {
    "average": 0.9612,
    "minimum": 0.8134,
    "granularity": "page"
  },
  "confidence_heuristic": 0.85,
  "api_usage": {
    "pages_processed": 24,
    "document_size_bytes": 3002783
  }
}
```

**Note:** The `model` field records the model that actually processed the document. The model is pinned to `mistral-ocr-4-1` (no `-latest` alias), so this should always match the configured model. If a replacement model was chosen after a retirement (see *Model Resolution*), documents processed before and after the switch can be told apart by this field.

#### 4. Sidecars (OCR 4)

| File | Condition | Content |
|------|-----------|---------|
| `{pdf_id}_confidence.json` | API confidence scores enabled (granularity `page` or `word`) | Per page: average/minimum scores; word-level details if granularity is `word` |
| `{pdf_id}_blocks.json` | `OCR_INCLUDE_BLOCKS=true` | Per page: dimensions + typed blocks (title, text, caption, table, ...) with bounding box coordinates |

Sidecars are kept out of `_metadata.json` because they can get large for long documents; `_metadata.json` only carries the document-level average/minimum.

---

## SQLite Tracking Schema

```sql
CREATE TABLE ocr_progress (
    pdf_id TEXT PRIMARY KEY,
    source_file TEXT NOT NULL,
    total_pages INTEGER,
    status TEXT CHECK(status IN ('pending', 'processing', 'completed', 'error')),
    output_path_md TEXT,
    output_path_txt TEXT,
    metadata_json TEXT,
    confidence REAL,
    confidence_heuristic REAL,
    api_confidence_min REAL,
    warnings TEXT,
    error_message TEXT,
    processing_start TIMESTAMP,
    processing_end TIMESTAMP,
    processing_duration_sec REAL,
    api_pages_used INTEGER,
    api_bytes_used INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

### Status Flow

```
pending → processing → completed
                    ↘ error
```

---

## Error Handling

### Retry Logic

| Error Type | Handling |
|------------|----------|
| 429 Rate Limit | Exponential backoff (2s, 4s, 8s, 16s, 32s) |
| 500/503 Server Error | Exponential backoff |
| Other errors | Immediate failure, logged to DB |

### Error Recovery

- **Checkpoint system**: Already-processed files are skipped on restart
- **Resume**: Re-run Cell 3 to continue after interruption
- **Manual reset**: Delete entry from SQLite to reprocess a file

---

## Quality Assurance

### Primary Confidence: API Scores (OCR 4)

The primary `confidence` value is the **average page confidence reported by
the OCR model** (0.0 - 1.0). Additionally tracked:

| Value | Meaning |
|-------|---------|
| `confidence` (DB) / `api_confidence.average` | Mean of per-page average scores |
| `api_confidence_min` (DB) / `api_confidence.minimum` | Worst page of the document — candidate for re-scanning |
| `confidence_heuristic` | Local heuristic score (see below) |

If API scores are disabled (`OCR_CONFIDENCE_GRANULARITY=none`), the heuristic
score becomes the primary `confidence` value.

### Secondary: Heuristic Score (0.0 - 1.0)

| Factor | Impact |
|--------|--------|
| Word count < 50 | -0.3 |
| Word count < 150 | -0.1 |
| No article headings (H2/H3) | -0.2 |
| No periodical/issue metadata | -0.1 |
| Many unusual characters (>50) | -0.2 |
| Articles found | +0.1 |
| Footnotes found | +0.05 |
| Tables found | +0.05 |

### Validation Warnings

- Empty OCR output
- Very short text (<20 words)
- No structural elements
- Unpaired Markdown syntax
- Excessive empty lines

---

## Notebook Structure

### Cell 1: Setup

- Install dependencies
- Initialize Mistral client
- Create directories
- Initialize SQLite database
- Load configuration from `.env`

### Model Resolution (Cell 1)

`resolve_ocr_model()` in `utils.py` checks the configured model with `client.models.retrieve()`:

- **Available**: used as is. A warning is logged if Mistral has announced a deprecation date, or if the id is a moving alias (`mistral-ocr-latest`, `mistral-ocr-4`).
- **Not found** (retired): `client.models.list()` is queried, OCR-capable models (`capabilities.ocr`) are listed with their aliases, deprecation dates and a suggestion (newest fully pinned version `mistral-ocr-X-Y`). The user chooses via an input box; without a valid choice a `ModelUnavailableError` is raised. The pipeline never switches models silently.

If the model disappears during a batch run, `process_pdf_with_ocr()` raises `ModelUnavailableError`; it is not retried, the file is marked `error` (so it is retried on the next run), and Cell 3 stops.

### Cell 2: File Discovery

- Scan `data/input/` recursively
- Collect file metadata (path, type, size)
- Output: `FILES_TO_PROCESS` list

### Cell 3: Batch OCR Processing

- Loop through files
- Skip already-completed files (checkpoint)
- Split large PDFs if needed
- Process with OCR API
- Save results and update database

### Cell 4: Cleanup

- Delete temporary PDF chunks
- Display storage statistics
- Preserve: database, results, original files

---

## Configuration (.env)

```bash
# Required
MISTRAL_API_KEY=your_api_key_here

# Optional (with defaults)
MISTRAL_MODEL=mistral-ocr-4-1
DELAY_SECONDS=2.0
MAX_RETRIES=5
TIMEOUT_SECONDS=120

# OCR 4 features
OCR_CONFIDENCE_GRANULARITY=page   # page (default) | word | none
OCR_INCLUDE_BLOCKS=false          # true: layout blocks with bounding boxes

# Tesseract cross-check
TESSERACT_LANG=deu                # deu_latf / frk for Fraktur, deu+eng
#TESSERACT_CMD=...                # if tesseract is not on PATH
#TESSDATA_PREFIX=...              # folder with *.traineddata
CROSSCHECK_DPI=300
```

---

## Tesseract Cross-Check

Separate notebook `tesseract_crosscheck.ipynb`, logic in `crosscheck.py`. Runs after the OCR pipeline on the results in `data/output/`, which it never modifies.

```
data/output/{pdf_id}.md  ──split at "# Seite N"──►  Mistral text per page
data/input/{source}      ──render 300 dpi──►  normalise background ──►  Tesseract (default, then --psm 11 if empty)
                                                        │
                              compare per page (word counts, share of Mistral words confirmed by Tesseract)
                                                        │
                          automatic verdict ok / review / remove
                                                        │
        data/crosscheck/{pdf_id}_crosscheck.json, crosscheck_pages.csv
                                                        │
              Cell 4: review widget (scan + both readings, Keep/Remove)  ──each click──►  overrides.csv
                                                        │
              overrides.csv  >  automatic verdict   ──►  clean/{pdf_id}.md|.txt + {pdf_id}_removed.json
```

- **Page mapping**: parts of split PDFs are mapped back to the source file via the first page in their id (`{stem}_p0121-0240` starts at page 121; `{stem}_chunk{k}` from versions up to 2.1.0 at page `(k-1) × 500 + 1`).
- **Background normalisation**: the local paper background (max filter + blur) is subtracted before Tesseract; without it, Tesseract reads nothing on grey, unevenly lit scans, which would make printed pages look blank.
- **Rules**: `TEXT_ON_BLANK_PAGE` (Tesseract finds no words, Mistral ≥ 3) → remove, or review if Tesseract sees low-confidence words; `INVENTED_TEXT`, `LOW_SUPPORT`, `MISSING_IN_MISTRAL` → review. Thresholds in `CrosscheckConfig`.
- **Repetition rule**: a *review* page whose Mistral text (≥ 200 characters) compresses to < 20 % with zlib (a loop of one sentence or formula; running prose ≈ 55 %) is upgraded to *remove* (`REPETITIVE_TEXT`). Only pages Tesseract does not confirm are affected, so tables of contents with dot leaders (also repetitive) stay untouched. Applied to earlier reports as well (`refine_results()`).
- **Manual review**: the automatic verdict is a proposal. `review_in_notebook()` (ipywidgets) shows each flagged page (scan thumbnail, Mistral text, Tesseract reading) with Keep/Remove buttons and saves every click to `overrides.csv` (`pdf_id, page, decision, note`). Manual decisions take precedence and survive re-runs. Only documents checked in the current run are reviewed; earlier ones can be reopened via `REVIEW_AGAIN`.
- **Cleaned copy**: removed pages are replaced by `<!-- crosscheck: Mistral text removed by crosscheck|manual (...) -->`; page headers and numbering stay intact; the removed text is kept verbatim in `clean/{pdf_id}_removed.json`.
- **Checkpoint**: documents with an existing `_crosscheck.json` are skipped unless `FORCE = True`.
- **Known limitation**: covers and title pages in large decorative type can be unreadable for Tesseract and are proposed as *remove*; this is why the review step exists.

---

## Performance

| Metric | Value |
|--------|-------|
| Processing time per page | 5-15 seconds |
| Rate with delay | ~30-40 pages/minute |
| 1000 pages | ~25-40 minutes |
| Estimated cost | $4 USD per 1000 pages (OCR 4) |
| Tesseract cross-check | ~0.3 s per page on 12 cores (2083 pages in ~10 min), no API costs |

---

## Security & Privacy

- API keys stored in `.env` (not versioned)
- PDFs and images are sent to Mistral inside the OCR request (Base64) and are not stored in the Mistral workspace
- Versions up to 2.1.0 uploaded PDFs to the Files API, where they remain until deleted; `mistral_files.py` lists and deletes them
- Zero Data Retention, formerly offered by Mistral for OCR by default, now has to be requested (see README, *Data Protection*)
- Original files remain local

---

## Contact & Responsibility

**Institution**: BBF | Research Library for the History of Education in Berlin

**License**: MIT License

---

**Last Updated**: 2026-12-15
**Version**: 3.0.0
