# Zenodo Upload Metadata

This file contains all metadata needed for uploading this repository to Zenodo.

---

## Basic Information

**Title**:
```
OCR Pipeline for Historical Print Periodicals using Mistral AI
```

**Description**:
```
A Jupyter-based batch OCR pipeline for processing scanned documents (PDF) and images (PNG, JPEG) using the Mistral OCR API, pinned to OCR 4 (mistral-ocr-4-1) for reproducible corpus processing, with a Tesseract cross-check that detects hallucinated text in the OCR output. Designed for historical print periodicals; handles printed text, forms, tables, and (with limitations) handwritten content (modern scripts; historical German scripts like Kurrent remain challenging - a separate pipeline is planned).

New in 3.0.0

* Change at Mistral: Mistral used to offer Zero Data Retention (ZDR) for its OCR by default, and earlier versions of this pipeline relied on that. Mistral has since changed this without notifying us: ZDR now has to be requested (pay-as-you-go only, at Mistral's discretion) and does not cover files uploaded via the Files API
* Our response - no files left at Mistral: PDFs are now sent inside the OCR request (Base64) instead of being uploaded to the Mistral Files API
* Splitting by size: to fit into these requests, large PDFs are now split by size as well as by page count; files processed with earlier versions are still recognised
* Important for users of version 2.1.0 or earlier: those versions sent PDFs via the Mistral Files API, where they remain until you delete them. The included script mistral_files.py lists and deletes them

Features

* Structured text extraction (headings, paragraphs, footnotes) in Markdown format
* API confidence scores per page (default) or per word (optional), with per-page details in a JSON sidecar
* Optional layout-block extraction: typed blocks (title, text, caption, table, ...) with bounding boxes
* Pinned model version with a fallback if Mistral retires it - a corpus is never processed with silently changing model versions
* Tesseract cross-check with manual review in the notebook: detects text that Mistral OCR invents, above all on blank pages
* Automatic PDF splitting for large documents (>45 MB or >1000 pages)
* SQLite checkpoint system for resumable processing
* No files left in the Mistral workspace: PDFs and images are sent inside the request
* Multilingual OCR support (Mistral OCR 4 covers 170 languages)

Quick Setup

1. Open the repository in a Jupyter-compatible environment (e.g., VSCode with Jupyter extension)
2. Get a Mistral API key from console.mistral.ai
3. Rename .env.template to .env and add your API key
4. Place your documents (PDF) or images (PNG, JPEG) in data/input/
5. Run notebooks/ocr_pipeline.ipynb
6. Optional: install Tesseract with German language data and run notebooks/tesseract_crosscheck.ipynb to check the results for hallucinations

Output

* Markdown files with preserved document structure
* Plain text files for downstream processing
* JSON metadata (model version, confidence scores, page count) plus optional sidecars for per-page confidence details and layout blocks
* Cross-check: page table, per-document reports, and cleaned copies of the texts with hallucinated pages removed (original output is never modified)

Data protection

* Scans are processed on Mistral's servers. Without ZDR, Mistral may retain inputs and outputs; clarify this before processing personal or otherwise protected material

Cost

* Experiment accounts available without cost via console.mistral.ai
* $4 USD per 1000 pages (Mistral OCR 4 API, as of June 2026)
* Tesseract cross-check runs locally without API costs
* Requires mistralai>=2.7.0 (Python SDK v2); the cross-check additionally requires Tesseract, pytesseract and ipywidgets
```

**Version**: `3.0.0`

**Publication Date**: `2026-12-15` (or your upload date)

**Version DOI**: `10.5281/zenodo.25255219` (reserved on Zenodo, entered in README and CITATION.cff before publishing)

**Version notes (3.0.0)**:
```
- Change at Mistral: Zero Data Retention, formerly offered for OCR by default, now has to be requested
- Our response: PDFs are sent as Base64 inside the OCR request; no upload to the Mistral Files API any more
- Large PDFs are split by size as well as by page count
- mistral_files.py: list and delete PDFs that versions up to 2.1.0 left in the Mistral workspace
```

**Upload Type**: `Software`

---

## Authors

**Author**:
```
Family Name: Lorenz
Given Names: Marco
Affiliation: BBF | Research Library for the History of Education in Berlin
ORCID: 0000-0002-0903-2100
```

---

## Keywords

```
OCR
Optical Character Recognition
Digital Humanities
Historical Periodicals
Print Periodicals
Mistral AI
Computer Vision
Jupyter Notebook
Python
Document Analysis
Text Extraction
Layout Analysis
Reproducible Research
Open Science
Document Processing
Historical Research
```

**Minimum 5-8 keywords recommended, use 10-15 for better discoverability**

---

## License

**License**: `MIT License`

**Reasoning**: Permissive open-source license allowing commercial and academic use with attribution.

---

## Related Identifiers

*Add after upload/publication:*

- **GitHub Repository**: `https://github.com/ma-wi-lo/pubs`
- **Is supplement to**: [Add DOI of related publication if applicable]
- **Is cited by**: [Add DOI of papers using this code]

---

## Communities

Recommended Zenodo communities to join:

1. **Digital Humanities** (if available)
2. **Open Science**
3. **Computational Methods**
4. **BBF | Research Library for the History of Education** (if institutional community exists)

*Search for communities on Zenodo during upload*

---

## Funding

*Optional - Add if applicable:*

```
Funder: [e.g., DFG, EU Horizon, etc.]
Grant Number: [Grant ID]
```

---

## Contributors

*Optional - Add co-authors or supervisors:*

```
Family Name: [NAME]
Given Names: [NAME]
Affiliation: [INSTITUTION]
Type: Supervisor / ProjectLeader / Researcher
```

---

## References

**Software References**:

1. Mistral AI SDK
   - URL: https://mistral.ai/
   - Type: Software dependency

2. Python
   - URL: https://www.python.org/
   - Version: 3.8+

3. Jupyter Notebook
   - URL: https://jupyter.org/

---

## Upload Checklist

Before uploading to Zenodo:

- [x] Update `CITATION.cff` with your actual name and ORCID
- [x] Update `README.md` GitHub URLs with your username
- [x] Verify all placeholder text is replaced (search for `YOUR-`)
- [ ] Test the pipeline on a clean system (fresh virtual environment)
- [ ] Create ZIP archive from the committed files only (`git archive` leaves out
  `.env` with the API key, scans in `data/input/`, OCR results and everything
  else that is not committed; `.gitattributes` also excludes the tracking DB
  backups in `data/tracking/`):
  ```bash
  # in the repository root, after committing
  git archive --format=zip --prefix=ocr-zeitschriften-mistral-public/ \
      -o ocr-mistral-periodicals-v3.0.0.zip HEAD:ocr-zeitschriften-mistral-public
  ```
  Do NOT zip the working folder directly: it contains `.env` (API key),
  copyrighted scans and OCR output.
- [ ] Verify ZIP contents (`unzip -l ...`: no .env, no *.db, no PDFs, no data except .gitkeep/README)
- [ ] File size < 50 GB (Zenodo limit)
- [ ] Review README for clarity and completeness

---

## Post-Upload Tasks

After receiving DOI from Zenodo:

1. **Update README.md**:
   - Replace `10.5281/zenodo.XXXXXX` with actual DOI
   - Add Zenodo badge at top

2. **Update CITATION.cff**:
   - Replace `10.5281/zenodo.XXXXXX` with actual DOI

3. **GitHub Release** (if using GitHub):
   - Create GitHub release with tag `v3.0.0`
   - Link to Zenodo DOI in release notes

4. **Documentation**:
   - Add DOI to CV, project website, etc.
   - Include in related publications

---

## Suggested Zenodo Upload Notes

**Additional Notes** (visible on Zenodo landing page):

```
This software package provides a complete, reproducible OCR workflow for digitizing historical print periodicals. It was developed as part of research infrastructure at BBF | Research Library for the History of Education in Berlin.

IMPORTANT NOTES:
- Requires Mistral AI API key (sign up at console.mistral.ai)
- API usage is not free ($4 USD per 1000 pages for OCR 4 as of June 2026)
- No sample data included to avoid copyright issues
- Tested with Python 3.8+ on Linux, macOS, and Windows
- For questions or bug reports, please open a GitHub issue

Citation: See CITATION.cff file or use Zenodo's citation export function.
```

---

## Alternative Publishing Options

If Zenodo is not suitable, consider:

1. **GitHub Releases**: Free, version-controlled, citable via Zenodo-GitHub integration
2. **OSF.io**: Open Science Framework, good for preprints + code
3. **Figshare**: Similar to Zenodo, 20 GB free storage
4. **Institutional Repository**: BBF or DIPF may have their own repository

---

**Last Updated**: 2026-12-15
