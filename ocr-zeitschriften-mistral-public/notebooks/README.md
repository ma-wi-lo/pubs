# Notebooks Directory

This directory contains the main OCR processing pipeline and supporting utilities.

---

## Files

### ocr_pipeline.ipynb

**Main processing notebook** - Complete workflow for batch OCR processing of scanned periodicals.

**Workflow**:
1. **Cell 1**: Setup and initialization (API client, model check with fallback, directories, database)
2. **Cell 2**: File discovery (find all PDFs/images in `data/input/`)
3. **Cell 3**: Batch OCR processing (with checkpoint system and retry logic)
4. **Cell 4**: Cleanup (delete temporary PDF chunks to free disk space)

**Usage**:
```bash
jupyter notebook ocr_pipeline.ipynb
```

Or execute non-interactively:
```bash
jupyter execute ocr_pipeline.ipynb
```

---

### tesseract_crosscheck.ipynb

**Hallucination check** - reads every page again with Tesseract and compares it with the Mistral output in `data/output/`. Pages where Tesseract finds no text but Mistral returns words are proposed for removal; other mismatches are marked *review*. A person confirms or overrules the proposals in a review sheet before the cleaned copies are written. Results go to `data/crosscheck/`; `data/output/` is not modified.

**Workflow**:
1. **Cell 1**: Setup (checks Tesseract installation and language data)
2. **Cell 2**: Cross-check new documents (documents with a report are skipped)
3. **Cell 3**: Overview of the proposals for this run
4. **Cell 4**: Review the flagged pages of the documents checked in this run (scan + both readings, Keep/Remove buttons; every click is saved to `overrides.csv`; earlier documents only via `REVIEW_AGAIN`)
5. **Cell 5**: Apply manual decisions and write cleaned texts (`clean/`, removed text kept in `_removed.json`)

Requires the Tesseract program with German language data, `pytesseract` and `ipywidgets` (for the review in Cell 4).

---

### crosscheck.py

Logic of the cross-check: page splitting of the Mistral Markdown, page rendering, background normalisation, Tesseract reading, comparison rules and thresholds (`CrosscheckConfig`), review sheet, overrides and cleaned copies.

---

### utils.py

**Helper functions** for the OCR pipeline.

**Key functions**:
- `resolve_ocr_model()` - Check the configured model; offer currently available OCR models if it was retired
- `init_tracking_database()` - Initialize SQLite checkpoint system
- `prepare_file_for_ocr()` - Split large PDFs by size and page count; leaves out parts that are already completed
- `is_file_processed()` - Check whether a file, or parts covering all of its pages, is completed
- `process_pdf_with_ocr()` - Send a file to the OCR endpoint (Base64, no upload to the Files API)
- `process_single_pdf()` - Complete OCR workflow for one file
- `get_processing_stats()` - Calculate cost and performance metrics
- `cleanup_temp_files()` - Remove temporary chunk files

All functions include comprehensive docstrings with type hints.

---

## Running the Pipeline

### Interactive Mode (Recommended)

1. Start Jupyter:
   ```bash
   jupyter notebook
   ```

2. Open `ocr_pipeline.ipynb`

3. Run cells sequentially (Shift+Enter)

### Command-Line Mode

Execute all cells:
```bash
cd notebooks
jupyter execute ocr_pipeline.ipynb
```

### Resuming Interrupted Processing

If processing is interrupted:
1. Re-run Cell 3 in the notebook
2. The checkpoint system automatically skips already-processed files
3. Processing continues where it left off

---

## Configuration

All configuration is done via `.env` file in the project root:

```
MISTRAL_API_KEY=your_api_key_here
MISTRAL_MODEL=mistral-ocr-4-1
DELAY_SECONDS=2.0
MAX_RETRIES=5
TIMEOUT_SECONDS=120

# OCR 4 features
OCR_CONFIDENCE_GRANULARITY=page   # page (default) | word | none
OCR_INCLUDE_BLOCKS=false          # true: layout blocks with bounding boxes

# Tesseract cross-check (optional)
TESSERACT_LANG=deu                # deu_latf / frk for Fraktur
#TESSERACT_CMD=...                # if tesseract is not on PATH
#TESSDATA_PREFIX=...              # if language data is in a separate folder
```

---

## Output

Results are saved to `../data/output/`:
- `.md` files - Structured Markdown
- `.txt` files - Plain text
- `_metadata.json` - Processing metadata (incl. document-level API confidence)
- `_confidence.json` - Per-page confidence scores; word-level if `OCR_CONFIDENCE_GRANULARITY=word`
- `_blocks.json` - OCR 4 layout blocks with bounding boxes (if `OCR_INCLUDE_BLOCKS=true`)

Processing state is tracked in `../data/tracking/ocr_progress.db`

Cross-check results are saved to `../data/crosscheck/`.

---

For detailed documentation, see:
- [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md) - System design
- [docs/LLM_WORKFLOW.md](../docs/LLM_WORKFLOW.md) - Prompt engineering details
