"""
OCR-Zeitschriften-Mistral: Tesseract cross-check

Independent second reading of every page with Tesseract (local,
deterministic) and page-by-page comparison with the Mistral OCR output, to
detect hallucinations -- above all on blank pages, where Mistral OCR tends
to invent text (repeated pangrams, Chinese sentences, meta statements like
"The image contains no text"). Mistral's own confidence scores do not flag
these pages (they often stay above 0.9).

Decision rules (Tesseract is the reference for "is there text on the page?"):

- TEXT_ON_BLANK_PAGE  Tesseract reads no words, Mistral returns words
                      -> remove (review if Tesseract sees low-confidence
                      words, e.g. display type on title pages)
- INVENTED_TEXT       Mistral returns far more words than Tesseract reads and
                      hardly any of them are confirmed by Tesseract -> review
- LOW_SUPPORT         both read text, but the words barely overlap -> review
- REPETITIVE_TEXT     a 'review' page whose Mistral text is a repetitive loop
                      (zlib ratio < 0.2) -> remove
- MISSING_IN_MISTRAL  Tesseract reads a lot, Mistral little (omission) -> review

The automatic verdict is a proposal. review_in_notebook() shows every
flagged page with scan and both readings and Keep/Remove buttons; each
decision is saved to overrides.csv at once and takes precedence when the
cleaned copy is written. Before Tesseract runs, the page background is
normalised (grey, unevenly lit paper otherwise makes Tesseract read nothing
on clearly printed pages).

Known limitation: covers and title pages in large decorative type can be
unreadable for Tesseract and may end up as 'remove' -- check the list.

Nothing in data/output/ is modified. Results go to data/crosscheck/:
- crosscheck_pages.csv       one row per page with both readings and the verdict
- {pdf_id}_crosscheck.json   per-document sidecar (also used as checkpoint)
- overrides.csv              manual decisions (pdf_id, page, decision, note)
- clean/{pdf_id}.md / .txt   Mistral output with removed pages replaced by
                             an HTML comment (page headers kept)
- clean/{pdf_id}_removed.json  removed Mistral text, verbatim (undo)

Requires the Tesseract binary with German language data ('deu'; 'deu_latf'
or 'frk' for Fraktur) and the Python package pytesseract.
"""

import json
import logging
import os
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import fitz  # PyMuPDF

logger = logging.getLogger(__name__)

# Must match the page separator written by utils.combine_pages_to_markdown()
PAGE_HEADER_RE = re.compile(r'^# Seite (\d+)\n', re.MULTILINE)
PAGE_FOOTER = "\n\n---\n\n"

SUPPORTED_SOURCES = ('.pdf', '.jpg', '.jpeg', '.png')


# ============================================================================
# CONFIGURATION
# ============================================================================

@dataclass
class CrosscheckConfig:
    tesseract_lang: str = "deu"          # 'deu+eng', 'deu_latf' (Fraktur), ...
    tesseract_cmd: Optional[str] = None  # path to tesseract.exe if not on PATH
    dpi: int = 300                       # render resolution for Tesseract
    workers: int = max(1, (os.cpu_count() or 2) // 2)
    min_word_conf: int = 60              # Tesseract word confidence to count a word
    blank_words: int = 3                 # fewer confident Tesseract words = blank page
    min_words_flag: int = 3              # Mistral words needed to flag a blank page
    invented_ratio: float = 0.3          # Tesseract < 30 % of Mistral's word count ...
    invented_support: float = 0.15       # ... and < 15 % of Mistral words confirmed
    support_min_words: int = 15          # both engines need this many words ...
    support_threshold: float = 0.35      # ... for the LOW_SUPPORT check
    missing_ratio: float = 0.3           # Mistral < 30 % of Tesseract words = omission
    repetition_threshold: float = 0.2    # zlib ratio below this = repetitive text
    repetition_min_chars: int = 200      # (only measured on texts this long)


# ============================================================================
# TEXT HELPERS
# ============================================================================

_IMAGE_REF_RE = re.compile(r'!\[[^\]]*\]\([^)]*\)')
_WORD_RE = re.compile(r'[^\W\d_]+', re.UNICODE)


def clean_mistral_text(markdown: str) -> str:
    """Strip image references and Markdown markup, keep the words."""
    text = _IMAGE_REF_RE.sub(' ', markdown)
    text = re.sub(r'[#*_|>`]+', ' ', text)
    text = re.sub(r'-{3,}', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def words_of(text: str) -> List[str]:
    """Letter-only tokens (digits and lone page numbers are ignored)."""
    return _WORD_RE.findall(text)


def normalize_word(word: str) -> str:
    return unicodedata.normalize('NFC', word).lower()


def lexical_support(mistral_words: List[str], tess_words: List[str]) -> Optional[float]:
    """
    Share of Mistral content words (>= 4 letters) that Tesseract also read.
    Real text typically scores 0.6-0.9 (Tesseract misreads some words);
    invented text scores far lower. None if there are no content words.
    """
    content = [normalize_word(w) for w in mistral_words if len(w) >= 4]
    if not content:
        return None
    tess_set = {normalize_word(w) for w in tess_words}
    return sum(1 for w in content if w in tess_set) / len(content)


# ============================================================================
# READING MISTRAL OUTPUT
# ============================================================================

def split_markdown_pages(markdown: str) -> Dict[int, str]:
    """
    Split a pipeline .md file into {page_number: page_markdown}.
    Page numbers are relative to the processed file (chunk-local).
    """
    parts = PAGE_HEADER_RE.split(markdown)
    pages = {}
    for i in range(1, len(parts), 2):
        body = parts[i + 1]
        if body.endswith(PAGE_FOOTER + "\n"):
            body = body[: -len(PAGE_FOOTER) - 1]
        elif body.endswith(PAGE_FOOTER):
            body = body[: -len(PAGE_FOOTER)]
        pages[int(parts[i])] = body.strip('\n')
    return pages


def find_source_files(input_dir: Path) -> Dict[str, Path]:
    """Map file stem -> source file (as in Cell 2 of the OCR notebook)."""
    sources = {}
    for root, _dirs, files in os.walk(input_dir):
        for name in files:
            path = Path(root) / name
            if path.suffix.lower() in SUPPORTED_SOURCES:
                sources.setdefault(path.stem, path)
    return sources


def resolve_source(pdf_id: str, sources: Dict[str, Path]) -> Tuple[Optional[Path], int]:
    """
    Find the source file of an output document and the page offset: parts of
    split PDFs ('{stem}_p0121-0240', or '{stem}_chunk{k}' up to version 2.1.0)
    start at their first page, all other documents at 0.
    """
    from utils import parse_part_id

    if pdf_id in sources:
        return sources[pdf_id], 0
    part = parse_part_id(pdf_id)
    if part and part[0] in sources:
        return sources[part[0]], part[1] - 1
    return None, 0


def discover_documents(output_dir: Path) -> List[str]:
    """All pdf_ids with Mistral output (*.md next to *_metadata.json)."""
    return sorted(
        p.stem for p in output_dir.glob('*.md')
        if (output_dir / f"{p.stem}_metadata.json").exists()
    )


def load_page_confidence(output_dir: Path, pdf_id: str) -> Dict[int, Dict[str, float]]:
    path = output_dir / f"{pdf_id}_confidence.json"
    if not path.exists():
        return {}
    with open(path, encoding='utf-8') as f:
        return {p['page']: p for p in json.load(f)}


# ============================================================================
# TESSERACT
# ============================================================================

def render_page(source: Path, page_index: int, dpi: int):
    """Render one page (0-based) as a grayscale PIL image."""
    from PIL import Image

    if source.suffix.lower() != '.pdf':
        return Image.open(source).convert('L')
    with fitz.open(source) as doc:
        pix = doc[page_index].get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
        return Image.frombytes('L', (pix.width, pix.height), pix.samples)


def normalize_background(image):
    """
    Flatten grey, unevenly lit paper to white before Tesseract.

    Tesseract's global binarisation fails on scans with grey paper and dark
    vignetting: clearly readable pages come back as empty or as noise, which
    would make them look blank. Subtracting an estimate of the local paper
    background fixes this; truly blank pages stay blank.
    """
    from PIL import ImageChops, ImageFilter, ImageOps

    background = (
        image.reduce(4)
        .filter(ImageFilter.MaxFilter(9))
        .filter(ImageFilter.GaussianBlur(8))
        .resize(image.size)
    )
    ink = ImageChops.subtract(ImageChops.invert(image), ImageChops.invert(background))
    return ImageOps.autocontrast(ImageChops.invert(ink), cutoff=1)


def tesseract_page(image, cfg: CrosscheckConfig) -> Dict[str, Any]:
    """
    Run Tesseract; return confident words, mean confidence and raw text.

    If the default layout analysis finds (almost) nothing, a second pass with
    --psm 11 (sparse text) is made before a page counts as blank: the default
    mode misses large display type on title pages and covers.
    """
    image = normalize_background(image)
    result = _tesseract_pass(image, cfg, '')
    if len(result['words']) < cfg.blank_words:
        sparse = _tesseract_pass(image, cfg, '--psm 11')
        if len(sparse['words']) > len(result['words']):
            result = sparse
    return result


def _tesseract_pass(image, cfg: CrosscheckConfig, config: str) -> Dict[str, Any]:
    import pytesseract

    if cfg.tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = cfg.tesseract_cmd
    data = pytesseract.image_to_data(
        image, lang=cfg.tesseract_lang, config=config,
        output_type=pytesseract.Output.DICT
    )
    words, confs, any_words = [], [], []
    for text, conf in zip(data['text'], data['conf']):
        conf = float(conf)
        if conf < 0 or not text.strip():
            continue
        # Any-confidence words of >= 3 letters: evidence that the page is not
        # blank, even if Tesseract cannot read it reliably (display type)
        any_words.extend(w for w in words_of(text) if len(w) >= 3)
        if conf >= cfg.min_word_conf:
            words.extend(words_of(text))
            confs.append(conf)
    return {
        'words': words,
        'any_words': any_words,
        'mean_conf': round(sum(confs) / len(confs), 1) if confs else None,
        'text': ' '.join(t for t in data['text'] if t.strip()),
    }


def check_tesseract_available(cfg: CrosscheckConfig) -> str:
    """Return the Tesseract version; raise with install hints if missing."""
    try:
        import pytesseract
    except ImportError as e:
        raise RuntimeError("Python package missing: pip install pytesseract") from e
    if not cfg.tesseract_cmd:
        # Windows installer does not add Tesseract to PATH
        default = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
        if os.name == 'nt' and default.exists():
            cfg.tesseract_cmd = str(default)
    if cfg.tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = cfg.tesseract_cmd
    try:
        version = str(pytesseract.get_tesseract_version())
        languages = pytesseract.get_languages(config='')
    except Exception as e:
        raise RuntimeError(
            "Tesseract binary not found. Install it (Windows: "
            "https://github.com/UB-Mannheim/tesseract/wiki, macOS: brew install "
            "tesseract tesseract-lang, Linux: apt install tesseract-ocr "
            "tesseract-ocr-deu) and set TESSERACT_CMD in .env if it is not on PATH."
        ) from e
    missing = [l for l in cfg.tesseract_lang.split('+') if l not in languages]
    if missing:
        raise RuntimeError(
            f"Tesseract language data missing: {missing}. Installed: {sorted(languages)}"
        )
    return version


# ============================================================================
# PAGE VERDICT
# ============================================================================

@dataclass
class PageResult:
    pdf_id: str
    page: int                 # page in the Mistral output (chunk-local)
    source_page: int          # page in the source file (1-based)
    mistral_words: int
    tess_words: int
    tess_mean_conf: Optional[float]
    support: Optional[float]  # share of Mistral words confirmed by Tesseract
    api_conf_avg: Optional[float]
    api_conf_min: Optional[float]
    flags: List[str] = field(default_factory=list)
    verdict: str = 'ok'       # ok | review | remove
    mistral_excerpt: str = ''
    tess_excerpt: str = ''
    repetition: Optional[float] = None  # zlib ratio of the Mistral text (low = repetitive)


def text_repetition(text: str) -> Optional[float]:
    """
    Compressed size / raw size of a text (zlib). Running prose scores about
    0.5-0.6; hallucinated loops (the same sentence or formula repeated
    hundreds of times) score below 0.05. Tables of contents with dot
    leaders are also repetitive (~0.1), which is why the rule below only
    applies to pages that Tesseract does not confirm.
    """
    import zlib

    data = text.encode('utf-8')
    if not data:
        return None
    return len(zlib.compress(data, 9)) / len(data)


_UNCONFIRMED_FLAGS = {'TEXT_ON_BLANK_PAGE', 'INVENTED_TEXT', 'MISSING_IN_MISTRAL', 'LOW_SUPPORT'}


def apply_repetition_rule(result: 'PageResult', mistral_text: str, cfg: 'CrosscheckConfig') -> 'PageResult':
    """
    Upgrade a 'review' page to 'remove' if Tesseract does not confirm the
    Mistral text AND that text is a repetitive loop (REPETITIVE_TEXT).
    Idempotent; also used on reports created before this rule existed.
    """
    ratio = text_repetition(mistral_text)
    result.repetition = round(ratio, 3) if ratio is not None else None
    if (
        result.verdict == 'review'
        and _UNCONFIRMED_FLAGS.intersection(result.flags)
        and len(mistral_text) >= cfg.repetition_min_chars
        and ratio is not None and ratio < cfg.repetition_threshold
    ):
        if 'REPETITIVE_TEXT' not in result.flags:
            result.flags.append('REPETITIVE_TEXT')
        result.verdict = 'remove'
    return result


def refine_results(results: List['PageResult'], output_dir: Path, cfg: 'CrosscheckConfig') -> List['PageResult']:
    """Apply the repetition rule to all pages of one document (e.g. loaded reports)."""
    if not results:
        return results
    pages = split_markdown_pages((output_dir / f"{results[0].pdf_id}.md").read_text(encoding='utf-8'))
    for r in results:
        apply_repetition_rule(r, clean_mistral_text(pages.get(r.page, '')), cfg)
    return results


def judge_page(
    m_words: List[str],
    tess_words: List[str],
    cfg: CrosscheckConfig,
    tess_any_words: Optional[List[str]] = None,
) -> Tuple[List[str], str, Optional[float]]:
    """
    Compare both readings of one page; return (flags, verdict, support).

    tess_words: words Tesseract read with confidence >= min_word_conf
    tess_any_words: words of >= 3 letters at any confidence; a page only
        counts as truly blank (-> remove) if there are fewer than
        blank_words of these, otherwise TEXT_ON_BLANK_PAGE is only 'review'.
    """
    flags: List[str] = []
    verdict = 'ok'
    order = {'ok': 0, 'review': 1, 'remove': 2}

    def escalate(level):
        nonlocal verdict
        if order[level] > order[verdict]:
            verdict = level

    m_n, t_n = len(m_words), len(tess_words)
    support = lexical_support(m_words, tess_words)

    if t_n < cfg.blank_words and m_n >= cfg.min_words_flag:
        flags.append('TEXT_ON_BLANK_PAGE')
        truly_blank = tess_any_words is None or len(tess_any_words) < cfg.blank_words
        escalate('remove' if truly_blank else 'review')
    elif (
        m_n >= cfg.support_min_words
        and t_n < cfg.invented_ratio * m_n
        and (support is None or support < cfg.invented_support)
    ):
        # Tesseract does see something on the page (e.g. handwriting,
        # display type it cannot read), so do not delete automatically
        flags.append('INVENTED_TEXT')
        escalate('review')
    elif (
        support is not None
        and m_n >= cfg.support_min_words
        and t_n >= cfg.support_min_words
        and support < cfg.support_threshold
    ):
        flags.append('LOW_SUPPORT')
        escalate('review')

    if t_n >= 30 and m_n < cfg.missing_ratio * t_n:
        flags.append('MISSING_IN_MISTRAL')
        escalate('review')

    return flags, verdict, support


# ============================================================================
# DOCUMENT CHECK
# ============================================================================

def check_document(
    pdf_id: str,
    output_dir: Path,
    source: Path,
    page_offset: int,
    cfg: CrosscheckConfig,
) -> List[PageResult]:
    """Run Tesseract on every page of one document and compare with Mistral."""
    with open(output_dir / f"{pdf_id}.md", encoding='utf-8') as f:
        pages = split_markdown_pages(f.read())
    conf = load_page_confidence(output_dir, pdf_id)

    def one(page_no: int) -> PageResult:
        m_text = clean_mistral_text(pages[page_no])
        m_words = words_of(m_text)
        source_page = page_offset + page_no
        tess = tesseract_page(render_page(source, source_page - 1, cfg.dpi), cfg)
        flags, verdict, support = judge_page(m_words, tess['words'], cfg, tess['any_words'])
        c = conf.get(page_no, {})
        return apply_repetition_rule(PageResult(
            pdf_id=pdf_id,
            page=page_no,
            source_page=source_page,
            mistral_words=len(m_words),
            tess_words=len(tess['words']),
            tess_mean_conf=tess['mean_conf'],
            support=round(support, 3) if support is not None else None,
            api_conf_avg=c.get('average'),
            api_conf_min=c.get('minimum'),
            flags=flags,
            verdict=verdict,
            mistral_excerpt=m_text[:200],
            tess_excerpt=tess['text'][:200],
        ), m_text, cfg)

    with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        return list(pool.map(one, sorted(pages)))


# ============================================================================
# MANUAL REVIEW: OVERRIDES
# ============================================================================

OVERRIDES_FILE = "overrides.csv"
OVERRIDE_COLUMNS = ['pdf_id', 'page', 'decision', 'note']
_COMMENT_RE = re.compile(r'^<!-- crosscheck: .*? -->$', re.MULTILINE)


def load_overrides(crosscheck_dir: Path) -> Dict[Tuple[str, int], Dict[str, str]]:
    """
    Read manual decisions from data/crosscheck/overrides.csv.

    Columns: pdf_id, page (page in the Mistral output, as in the page table),
    decision ('keep' or 'remove'), note (free text). Manual decisions take
    precedence over the automatic verdict.
    """
    import csv

    path = crosscheck_dir / OVERRIDES_FILE
    if not path.exists():
        return {}
    overrides = {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        for line_no, row in enumerate(csv.DictReader(f), start=2):
            decision = (row.get('decision') or '').strip().lower()
            if not decision:
                continue
            if decision not in ('keep', 'remove'):
                raise ValueError(
                    f"{path.name}, line {line_no}: decision must be 'keep' or "
                    f"'remove', not {row.get('decision')!r}"
                )
            key = (row['pdf_id'].strip(), int(row['page']))
            overrides[key] = {'decision': decision, 'note': (row.get('note') or '').strip()}
    return overrides


def save_overrides(
    overrides: Dict[Tuple[str, int], Dict[str, str]],
    crosscheck_dir: Path,
) -> Path:
    """Write all manual decisions to overrides.csv (sorted, UTF-8 with BOM for Excel)."""
    import csv

    path = crosscheck_dir / OVERRIDES_FILE
    crosscheck_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    with open(tmp, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(OVERRIDE_COLUMNS)
        for (pdf_id, page), o in sorted(overrides.items()):
            writer.writerow([pdf_id, page, o['decision'], o.get('note', '')])
    tmp.replace(path)
    return path


def effective_decisions(
    results: List[PageResult],
    overrides: Dict[Tuple[str, int], Dict[str, str]],
) -> Dict[int, Dict[str, str]]:
    """
    Pages to remove after applying manual overrides:
    {page: {'by': 'crosscheck'|'manual', 'reason': ...}}.
    """
    removed = {}
    for r in results:
        manual = overrides.get((r.pdf_id, r.page))
        if manual:
            if manual['decision'] == 'remove':
                removed[r.page] = {'by': 'manual', 'reason': manual['note'] or 'manual review'}
        elif r.verdict == 'remove':
            removed[r.page] = {'by': 'crosscheck', 'reason': ', '.join(r.flags)}
    return removed


def write_clean_output(
    pdf_id: str,
    output_dir: Path,
    clean_dir: Path,
    results: List[PageResult],
    overrides: Optional[Dict[Tuple[str, int], Dict[str, str]]] = None,
) -> Tuple[Path, int]:
    """
    Write a cleaned copy of the Mistral Markdown/plain text.

    Pages to remove (automatic verdict 'remove', corrected by manual
    overrides) are replaced by an HTML comment in the .md and left empty in
    the .txt; page headers and numbering stay intact. The removed Mistral
    text is kept verbatim in clean/{pdf_id}_removed.json, so every removal
    can be undone. Nothing in output_dir is changed.

    Returns:
        (path of the cleaned .md, number of removed pages)
    """
    from utils import markdown_to_plaintext

    with open(output_dir / f"{pdf_id}.md", encoding='utf-8') as f:
        pages = split_markdown_pages(f.read())
    removed = effective_decisions(results, overrides or {})

    parts = []
    for page_no in sorted(pages):
        parts.append(f"# Seite {page_no}\n")
        if page_no in removed:
            info = removed[page_no]
            parts.append(
                f"<!-- crosscheck: Mistral text removed by {info['by']} "
                f"({info['reason']}); original in {pdf_id}_removed.json -->"
            )
        else:
            parts.append(pages[page_no])
        parts.append(PAGE_FOOTER)
    markdown = "\n".join(parts)

    clean_dir.mkdir(parents=True, exist_ok=True)
    md_path = clean_dir / f"{pdf_id}.md"
    md_path.write_text(markdown, encoding='utf-8')
    plain = markdown_to_plaintext(_COMMENT_RE.sub('', markdown))
    (clean_dir / f"{pdf_id}.txt").write_text(plain, encoding='utf-8')

    removed_path = clean_dir / f"{pdf_id}_removed.json"
    if removed:
        payload = [
            {'page': p, 'removed_by': info['by'], 'reason': info['reason'],
             'mistral_markdown': pages[p]}
            for p, info in sorted(removed.items())
        ]
        removed_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    elif removed_path.exists():
        removed_path.unlink()
    return md_path, len(removed)


# ============================================================================
# MANUAL REVIEW: IN THE NOTEBOOK (ipywidgets)
# ============================================================================

def review_in_notebook(
    results: List[PageResult],
    output_dir: Path,
    input_dir: Path,
    crosscheck_dir: Path,
    include: Tuple[str, ...] = ('remove', 'review'),
):
    """
    Interactive review of the flagged pages inside the notebook: one page at
    a time with scan, Mistral text and Tesseract reading, and Keep / Remove
    buttons. Every click is saved to overrides.csv immediately; there is no
    file to download or move. Starts at the first page without a manual
    decision.

    Returns the widget (display it as the last expression of the cell).
    """
    import html
    import io
    import ipywidgets as w

    sources = find_source_files(input_dir)
    overrides = load_overrides(crosscheck_dir)
    flagged = [r for r in results if r.verdict in include or (r.pdf_id, r.page) in overrides]
    flagged.sort(key=lambda r: (r.verdict != 'remove', r.pdf_id, r.page))
    if not flagged:
        return w.HTML("<b>No flagged pages: nothing to review.</b>")

    page_cache: Dict[str, Dict[int, str]] = {}

    def mistral_page(r):
        if r.pdf_id not in page_cache:
            page_cache[r.pdf_id] = split_markdown_pages(
                (output_dir / f"{r.pdf_id}.md").read_text(encoding='utf-8'))
        return page_cache[r.pdf_id].get(r.page, '')

    def thumbnail(r) -> bytes:
        source, offset = resolve_source(r.pdf_id, sources)
        if source is None:
            return b''
        image = render_page(source, offset + r.page - 1, 72)
        image.thumbnail((380, 560))
        buffer = io.BytesIO()
        image.convert('L').save(buffer, format='PNG')
        return buffer.getvalue()

    pre = "white-space:pre-wrap;font-size:12px;max-height:520px;overflow:auto;margin:0;"
    header = w.HTML()
    image = w.Image(format='png', layout=w.Layout(width='380px'))
    mistral = w.HTML(layout=w.Layout(width='42%'))
    tesseract = w.HTML(layout=w.Layout(width='28%'))
    note = w.Text(placeholder='note (optional)', layout=w.Layout(width='40%'))
    status = w.HTML()
    keep_btn = w.Button(description='Keep', button_style='success', icon='check')
    remove_btn = w.Button(description='Remove', button_style='danger', icon='times')
    back_btn = w.Button(description='Back', icon='arrow-left')
    next_btn = w.Button(description='Next', icon='arrow-right')

    undecided = [i for i, r in enumerate(flagged) if (r.pdf_id, r.page) not in overrides]
    state = {'i': undecided[0] if undecided else 0}

    def summary():
        done = sum((r.pdf_id, r.page) in overrides for r in flagged)
        return f"{done} of {len(flagged)} pages decided"

    def show():
        r = flagged[state['i']]
        key = (r.pdf_id, r.page)
        manual = overrides.get(key)
        proposal = 'remove' if r.verdict == 'remove' else 'keep'
        header.value = (
            f"<b>{state['i'] + 1} / {len(flagged)}</b> · <b>{html.escape(r.pdf_id)}</b>, page {r.page} · "
            f"proposal: <b>{proposal}</b> ({r.verdict}: {html.escape(', '.join(r.flags))}) · "
            f"Mistral {r.mistral_words} words, Tesseract {r.tess_words} words, "
            f"overlap {r.support if r.support is not None else '–'}"
        )
        image.value = thumbnail(r)
        mistral.value = f"<b>Mistral</b><pre style='{pre}'>{html.escape(mistral_page(r)[:3000]) or '(empty)'}</pre>"
        tesseract.value = f"<b>Tesseract</b><pre style='{pre}'>{html.escape(r.tess_excerpt) or '(nothing read)'}</pre>"
        note.value = manual.get('note', '') if manual else ''
        decided = f"your decision: <b>{manual['decision']}</b>" if manual else "not decided yet"
        status.value = f"{decided} · {summary()}"

    def decide(decision):
        r = flagged[state['i']]
        overrides[(r.pdf_id, r.page)] = {'decision': decision, 'note': note.value.strip()}
        save_overrides(overrides, crosscheck_dir)
        if state['i'] < len(flagged) - 1:
            state['i'] += 1
            show()
        else:
            show()
            status.value += " · <b>last page reached; run the next cell to write the cleaned texts</b>"

    def move(step):
        state['i'] = max(0, min(len(flagged) - 1, state['i'] + step))
        show()

    keep_btn.on_click(lambda _: decide('keep'))
    remove_btn.on_click(lambda _: decide('remove'))
    back_btn.on_click(lambda _: move(-1))
    next_btn.on_click(lambda _: move(1))
    show()

    return w.VBox([
        header,
        w.HBox([image, mistral, tesseract]),
        w.HBox([keep_btn, remove_btn, note, back_btn, next_btn]),
        status,
    ])


# ============================================================================
# REPORTS
# ============================================================================

def save_document_report(
    pdf_id: str,
    crosscheck_dir: Path,
    results: List[PageResult],
    cfg: CrosscheckConfig,
    tesseract_version: str,
) -> Path:
    """Per-document sidecar: settings, counts and all page results."""
    path = crosscheck_dir / f"{pdf_id}_crosscheck.json"
    payload = {
        'pdf_id': pdf_id,
        'tesseract_version': tesseract_version,
        'config': asdict(cfg),
        'pages': len(results),
        'remove': sum(r.verdict == 'remove' for r in results),
        'review': sum(r.verdict == 'review' for r in results),
        'results': [asdict(r) for r in results],
    }
    crosscheck_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


def load_document_report(crosscheck_dir: Path, pdf_id: str) -> Optional[List[PageResult]]:
    path = crosscheck_dir / f"{pdf_id}_crosscheck.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    return [PageResult(**r) for r in data['results']]
