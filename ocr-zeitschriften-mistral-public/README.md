# OCR Pipeline for Historical Print Periodicals using Mistral AI

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.17631912.svg)](https://doi.org/10.5281/zenodo.17631912)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

**A Jupyter-based OCR pipeline for batch processing scanned periodicals using the Mistral OCR API**

This repository provides a complete, reproducible workflow for converting scanned historical print periodicals (PDFs and images) into structured, searchable text documents using the Mistral OCR API (pinned model: `mistral-ocr-4-1`), plus a Tesseract cross-check that detects hallucinated text in the Mistral output.

---

## What's New in 3.0.0

- **Change at Mistral**: Mistral used to offer Zero Data Retention (ZDR) for its OCR by default, and earlier versions of this pipeline relied on that. Mistral has since changed this without notifying us: ZDR now has to be requested (pay-as-you-go only, at Mistral's discretion) and does not cover files uploaded via the Files API.
- **Our response - no files left at Mistral**: PDFs are now sent inside the OCR request (Base64) instead of being uploaded to the Mistral Files API.
- **Splitting by size**: to fit into these requests, large PDFs are now split by size as well as by page count, so every part stays within Mistral's 50 MB limit. Parts are named after their pages (`{name}_p0001-0120`). Files processed with earlier versions (`{name}_chunk1`, ...) are still recognised and not processed again.
- **Important for users of version 2.1.0 or earlier**: those versions sent PDFs via the Mistral Files API, where they remain until you delete them. See [Data Protection](#data-protection-what-happens-to-your-files) to find and delete these files.

## What's New in 2.1.0

- **Model updated to `mistral-ocr-4-1`**: Mistral has retired `mistral-ocr-4-0` (the API now answers *model not found*).
- **Fallback for retired models**: Cell 1 checks the configured model. If it no longer exists, it lists the OCR models that are currently available and lets you choose a replacement (Enter = newest pinned version). The pipeline never switches models silently; if a model disappears during a batch run, Cell 3 stops instead of failing every remaining file.
- **Tesseract cross-check** (new notebook `tesseract_crosscheck.ipynb`): reads every page again with Tesseract and compares it with the Mistral output, to find hallucinated text, above all on blank pages; flagged pages are confirmed or overruled in a review sheet before anything is removed (see below).
- Fix: PDFs that were split into parts (> 50 MB or > 1000 pages) were never recognised as processed and would have been sent to the API again on every run; they are now skipped once all parts are completed, and an interrupted run resumes with the missing parts.
- Fix: the retry logic no longer retries *model not found* errors (the error body contains `"code":"1500"`, which was mistaken for an HTTP 500).

## What's New in 2.0.0

Version 2.0.0 targets **Mistral OCR 4**. Key changes compared to earlier releases (archived on [Zenodo](https://doi.org/10.5281/zenodo.17631912)):

- Model pinned to a fixed OCR 4 version instead of the `mistral-ocr-latest` alias (reproducible corpus processing)
- API confidence scores replace the local heuristic as primary quality signal; per-page details in a new `_confidence.json` sidecar
- Optional layout-block extraction with bounding boxes (`_blocks.json` sidecar)
- Requires `mistralai>=2.7.0` (SDK v2, new import path); API pricing changed to $4 per 1000 pages

---

## Features

- **Structured OCR**: Preserves layout structure (headings, paragraphs, footnotes) using Markdown formatting
- **API Confidence Scores**: Model confidence per page (default) or per word (optional); a local heuristic score is additionally computed
- **Layout Blocks** (optional): Typed blocks (title, text, caption, table, ...) with bounding boxes, saved as `_blocks.json` sidecar files
- **Pinned Model**: `mistral-ocr-4-1` instead of the `-latest` alias, so a corpus is never processed with silently changing model versions; if Mistral retires the version, you choose a replacement from the currently available models
- **Tesseract Cross-Check**: independent second reading of every page to detect and sort out hallucinated text (e.g. on blank pages)
- **Batch Processing**: Process multiple documents with automatic checkpoint system for resumability
- **No Files Left at Mistral**: PDFs and images are sent inside the request and not stored in your Mistral workspace
- **PDF Splitting**: PDFs over 45 MB or 1000 pages are automatically split into parts of at most 45 MB and 500 pages
- **Robust Error Handling**: Exponential backoff retry logic for API failures
- **Multiple Output Formats**: Markdown (.md), Plain Text (.txt), and JSON metadata
- **Progress Tracking**: SQLite-based checkpoint system allows resuming interrupted processing

---

## Use Cases

This pipeline is designed for researchers and digital humanities practitioners working with:
- Historical periodicals and journals
- Scanned newspaper archives
- Magazine collections
- Academic journal archives
- Any multi-page printed documents requiring structured text extraction

---

## Requirements

### API Access

**Mistral API Key required**: Sign up at [console.mistral.ai](https://console.mistral.ai) to obtain an API key.

**Pricing**: $4 USD per 1000 pages (OCR 4, as of June 2026; check current Mistral pricing — the Batch API offers $2 per 1000 pages but is not used by this pipeline)

**Data protection**: Scans are processed on Mistral's servers. Read [Data Protection](#data-protection-what-happens-to-your-files) before processing protected material.

### Software Dependencies

- Python 3.8+
- Jupyter Notebook
- See `requirements.txt` for complete Python package list

---

## Installation

### 1. Clone or Download Repository

```bash
git clone https://github.com/ma-wi-lo/pubs.git
cd pubs/ocr-zeitschriften-mistral-public
```

### 2. Create Virtual Environment (Recommended)

```bash
python -m venv venv
source venv/bin/activate  # Linux/Mac
# or
venv\Scripts\activate     # Windows
```

### 3. Install Dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure API Key

Create a `.env` file in the project root directory:

```bash
# .env
MISTRAL_API_KEY=your_mistral_api_key_here
MISTRAL_MODEL=mistral-ocr-4-1
DELAY_SECONDS=2.0
MAX_RETRIES=5
TIMEOUT_SECONDS=120

# OCR 4 features
OCR_CONFIDENCE_GRANULARITY=page   # page (default) | word | none
OCR_INCLUDE_BLOCKS=false          # true: layout blocks with bounding boxes
```

**Template available**: Copy `.env.template` and fill in your API key.

---

## Usage

### Quick Start

1. **Add Input Files**: Place your PDF or image files in `data/input/`
2. **Open Notebook**: `jupyter notebook notebooks/ocr_pipeline.ipynb`
3. **Run All Cells**: Execute the notebook cells in order

### Workflow Overview

**Cell 1: Setup**
- Initializes Mistral API client
- Checks that the configured model is still available; if not, lists the current OCR models and asks for a replacement
- Creates directory structure (`data/input/`, `data/output/`, `data/tracking/`)
- Sets up SQLite checkpoint database

**Cell 2: File Discovery**
- Scans `data/input/` for PDFs (`.pdf`) and images (`.jpg`, `.jpeg`, `.png`)
- Displays file statistics (count, total size)

**Cell 3: Batch OCR Processing**
- Processes all discovered files with Mistral OCR API (OCR 4, pinned model)
- Splits PDFs over 45 MB or 1000 pages into parts
- Skips already-processed files (resumable)
- Saves results as `.md`, `.txt`, and `_metadata.json`
- Depending on configuration: `_blocks.json` (layout blocks) and `_confidence.json` (word-level scores)

**Cell 4: Cleanup (Optional)**
- Removes temporary PDF chunk files from `data/tracking/pdf_chunks/`
- Frees up disk space while preserving original files and OCR results

### Output Formats

All output files are saved to `data/output/`:

**1. Markdown (`.md`)**
- Structured full text with headings, paragraphs, and footnotes
- Preserves document hierarchy

**2. Plain Text (`.txt`)**
- Same content without Markdown formatting
- Useful for downstream text mining

**3. JSON Metadata (`_metadata.json`)**
```json
{
  "total_pages": 120,
  "model": "mistral-ocr-4-1",
  "word_count": 12340,
  "api_confidence": {
    "average": 0.9612,
    "minimum": 0.8134,
    "granularity": "page"
  },
  "confidence_heuristic": 0.85
}
```

The primary confidence score is the API average page confidence. A local heuristic score is additionally stored as `confidence_heuristic`; the minimum page confidence flags the worst page of a document (candidate for re-scanning). Per-page details are stored in the `_confidence.json` sidecar, not in `_metadata.json` (the array would dominate the file for long documents).

**4. Sidecar Files**
- `{name}_confidence.json` — per-page confidence scores (whenever API scores are enabled); includes word-level scores if `OCR_CONFIDENCE_GRANULARITY=word`
- `{name}_blocks.json` — typed layout blocks with bounding boxes (if `OCR_INCLUDE_BLOCKS=true`)

### When the Pinned Model Is Retired

Mistral retires model versions from time to time. If the model in `MISTRAL_MODEL` no longer exists, Cell 1 prints the OCR models that are currently available, for example:

```
OCR model 'mistral-ocr-4-0' is no longer available at the Mistral API.
Currently available OCR models:
  [1] mistral-ocr-4-1  (same as mistral-ocr-4, mistral-ocr-latest; SUGGESTED)
  [2] mistral-ocr-3-0  (same as mistral-ocr-2512, mistral-ocr-3)
  ...
Choose a model by number or id [Enter = mistral-ocr-4-1] (or 'q' to abort):
```

The choice applies to the current session; set `MISTRAL_MODEL` in `.env` to make it permanent. Documents that were already processed keep their results; `_metadata.json` records the model that processed each document, so a corpus processed with two model versions stays traceable. Moving aliases (`mistral-ocr-latest`, `mistral-ocr-4`) are marked as not reproducible.

---

## Tesseract Cross-Check (Hallucination Detection)

Mistral OCR sometimes invents text, above all on **blank or nearly blank pages**: repeated pangrams (*"The quick brown fox jumps over the lazy dog"*, up to several hundred words), Chinese sentences, or statements like *"The image contains no text"*. Mistral's own confidence scores do **not** flag these pages; they typically stay above 0.9.

The notebook `notebooks/tesseract_crosscheck.ipynb` reads every page again with [Tesseract](https://github.com/tesseract-ocr/tesseract) (local, no API costs) and compares the two readings page by page:

| Flag | Condition | Verdict |
|---|---|---|
| `TEXT_ON_BLANK_PAGE` | Tesseract reads no words, Mistral returns ≥ 3 | **remove** (review if Tesseract sees low-confidence words) |
| `INVENTED_TEXT` | Tesseract reads < 30 % of Mistral's word count and confirms < 15 % of its words | review |
| `LOW_SUPPORT` | both read ≥ 15 words, < 35 % of Mistral's words confirmed | review |
| `MISSING_IN_MISTRAL` | Tesseract reads ≥ 30 words, Mistral < 30 % of that | review |
| `REPETITIVE_TEXT` | a *review* page whose Mistral text (≥ 200 characters) is a repetitive loop, e.g. one sentence or formula repeated hundreds of times | review → **remove** |

**The automatic verdict is a proposal; a person decides.** Covers and title pages in large decorative type can be unreadable for Tesseract and look exactly like hallucinated title lines, so the notebook includes a manual review step:

1. **Review in the notebook** (Cell 4): the flagged pages of the documents checked in this run, one at a time, with the scan next to the Mistral text and the Tesseract reading, the automatic proposal, and *Keep / Remove* buttons. Every click is saved at once; the review can be interrupted and resumed.
2. **Overrides** (`data/crosscheck/overrides.csv`, columns `pdf_id, page, decision, note`): manual decisions take precedence over the automatic verdict and survive re-runs; they also document what was decided by a person and what by the script. Documents checked in earlier runs are not shown again unless listed in `REVIEW_AGAIN`.
3. **Nothing is lost**: the cleaned copies (`clean/{name}.md`, `.txt`) replace removed pages by a comment naming who removed them (*crosscheck* or *manual*); the removed Mistral text is kept verbatim in `clean/{name}_removed.json`.

`data/output/` is never modified. Further results in `data/crosscheck/`: a page table (`crosscheck_pages.csv`) and one report per document (`{name}_crosscheck.json`, also used as checkpoint).

**Test run** (14 books, 2083 pages, about 10 minutes on 12 cores): 42 pages proposed for removal, 8 for review. A manual review of all 50 flagged pages agreed with 46 proposals; the remaining 4 were three *review* pages with short garbage and one decorative cover proposed for removal. Genuine text pages were confirmed by Tesseract at ≥ 89 % of words (5th percentile). Reviewing the 50 flagged pages in the notebook takes a few minutes.

**Requirements**: Tesseract with German language data (Windows: [UB Mannheim installer](https://github.com/UB-Mannheim/tesseract/wiki), macOS: `brew install tesseract tesseract-lang`, Linux: `apt install tesseract-ocr tesseract-ocr-deu`) and `pytesseract` (in `requirements.txt`). Optional settings in `.env`: `TESSERACT_CMD`, `TESSDATA_PREFIX`, `TESSERACT_LANG` (`deu_latf` / `frk` for Fraktur), `CROSSCHECK_DPI`.

---

## Data Protection: What Happens to Your Files

**Since version 3.0.0**, PDFs and images are sent to the OCR endpoint inside the request (Base64). The pipeline no longer stores any file in your Mistral workspace.

**Versions up to 2.1.0 left PDFs behind.** They uploaded every PDF to the Mistral Files API and never deleted it. Mistral keeps such files [until you delete them](https://docs.mistral.ai/resources/known-limitations), and by default they are visible to your whole workspace. If you used an earlier version with PDFs, check your workspace (run in the project root, where `.env` is):

```bash
python mistral_files.py            # list only; saves an inventory as CSV
python mistral_files.py --delete   # delete the OCR uploads (asks for confirmation)
```

Deletion is permanent and covers all files with purpose `ocr` in the workspace of your API key, including those of other projects. Check the inventory first. (The script's messages are in German.)

**Base64 does not replace Zero Data Retention (ZDR).** It avoids permanent storage in the workspace, but Mistral still processes the content of each request. Without ZDR, Mistral may retain inputs and outputs; we found no retention period for OCR requests in the documentation. Mistral used to offer ZDR for its OCR by default, but has changed this without notifying us: it now [has to be requested](https://help.mistral.ai/en/articles/347612-can-i-activate-zero-data-retention-zdr), is available only with pay-as-you-go, and is granted at Mistral's discretion. It covers `/v1/ocr`, but not `/v1/files`. Clarify this before processing personal or otherwise protected material. (As of December 2026; check the current terms.)

---

## Project Structure

```
ocr-zeitschriften-mistral-public/
├── README.md                    # This file
├── LICENSE                      # MIT License
├── CITATION.cff                 # Citation metadata
├── requirements.txt             # Python dependencies
├── .env.template                # API key template
├── .gitignore
├── mistral_files.py             # List/delete files left in the Mistral workspace
├── notebooks/
│   ├── ocr_pipeline.ipynb       # Main processing notebook
│   ├── tesseract_crosscheck.ipynb  # Hallucination check with Tesseract
│   ├── utils.py                 # Helper functions
│   ├── crosscheck.py            # Cross-check logic
│   └── README.md                # Notebook documentation
├── data/
│   ├── input/                   # Place your PDFs/images here
│   ├── output/                  # OCR results (.md, .txt, .json)
│   ├── tracking/                # SQLite database + temp chunks
│   └── crosscheck/              # Cross-check reports, overrides, cleaned texts
└── docs/
    ├── ARCHITECTURE.md          # System architecture overview
    └── LLM_WORKFLOW.md          # Prompt engineering details
```

---

## Performance

**Processing Speed**:
- ~5-15 seconds per page (depending on complexity)
- ~40 pages/minute with rate limiting
- 1000 pages: ~25-40 minutes

**OCR Quality**:
- Character Accuracy Rate (CAR): 90-95% for good-quality scans
- Layout Recognition: >95% (headings, paragraphs, footnotes)

**Costs** (estimated):
- $4 USD per 1000 pages (Mistral OCR 4 API pricing, June 2026)

---

## Troubleshooting

### API Key Not Found

```
ValueError: MISTRAL_API_KEY nicht gefunden!
```

**Solution**: Create `.env` file in project root with `MISTRAL_API_KEY=your_key_here`

### Model Not Found / Retired

```
OCR model 'mistral-ocr-4-0' is no longer available at the Mistral API.
```

**Solution**: Choose one of the listed models in Cell 1 (Enter = suggestion) and set `MISTRAL_MODEL` in `.env` accordingly.

### Rate Limit Error (429)

**Solution**: Increase `DELAY_SECONDS` in `.env` (e.g., to 3.0 or 4.0)

### Timeout on Large PDFs

**Solution**: Increase `TIMEOUT_SECONDS` in `.env` (e.g., to 180 or 240)

### Resuming Interrupted Processing

The checkpoint system automatically skips already-processed files. Simply re-run Cell 3 to continue where you left off. PDFs that were split into parts are skipped once the completed parts cover all pages; after an interruption, only the missing pages are processed. Files are identified by their file name, so do not rename a PDF after it has been processed (it would be processed, and billed, again).

To manually reset a file's processing status, delete its entry from the SQLite database at `data/tracking/ocr_progress.db`.

---

## Documentation

- **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**: Detailed system architecture, data flow, and error handling
- **[docs/LLM_WORKFLOW.md](docs/LLM_WORKFLOW.md)**: Prompt engineering approach and API configuration
- **[notebooks/utils.py](notebooks/utils.py)**: All helper functions with comprehensive docstrings
- **[notebooks/crosscheck.py](notebooks/crosscheck.py)**: Tesseract cross-check rules and thresholds

---

## Citation

If you use this pipeline in your research, please cite:

```bibtex
@software{ocr_mistral_periodicals_2026,
  author = {Lorenz, Marco},
  title = {OCR Pipeline for Historical Print Periodicals using Mistral AI},
  year = {2026},
  version = {3.0.0},
  doi = {10.5281/zenodo.25255219},
  url = {https://github.com/ma-wi-lo/pubs}
}
```

**Note:** The DOI above identifies version 3.0.0. The concept DOI [10.5281/zenodo.17631912](https://doi.org/10.5281/zenodo.17631912) always resolves to the latest version; earlier versions remain citable via their own version DOIs on Zenodo (2.1.0: [10.5281/zenodo.24118852](https://doi.org/10.5281/zenodo.24118852), 2.0.0: [10.5281/zenodo.21480551](https://doi.org/10.5281/zenodo.21480551)).

See [CITATION.cff](CITATION.cff) for structured citation metadata.

---

## Contributing

This is a research code repository. Contributions, bug reports, and suggestions are welcome via GitHub Issues.

---

## License

This project is licensed under the **MIT License** - see [LICENSE](LICENSE) file for details.

**Summary**: You are free to use, modify, and distribute this code for any purpose, including commercial use, provided you include the original copyright notice.

---

## Acknowledgments

- **Mistral AI** for providing the OCR Vision API
- **BBF | Research Library for the History of Education in Berlin** for institutional support
- Documentation and packaging assisted by Claude (Anthropic AI)

---

## Contact

For questions or collaborations:
- Open an issue on GitHub
- Contact: Marco Lorenz (m.lorenz@dipf.de)
- Institution: BBF | Research Library for the History of Education in Berlin

---

**Version**: 3.0.0
**Last Updated**: 2026-12-15
**Status**: Production Ready
