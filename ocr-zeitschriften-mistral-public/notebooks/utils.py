"""
OCR-Zeitschriften-Mistral: Utility Functions

Helper functions for OCR processing of historical GDR periodicals using
the Mistral OCR API (pinned model: mistral-ocr-4-1). Capabilities:

- API confidence scores (page-level by default, word-level optional),
  complemented by a local heuristic score
- Optional block extraction (include_blocks): typed layout blocks with
  bounding boxes, saved as a separate ``{pdf_id}_blocks.json`` sidecar

Requires mistralai SDK >= 2.7.0 (import path: ``mistralai.client``).
"""

import os
import json
import logging
import re
import sqlite3
import time
import base64
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd
import fitz  # PyMuPDF
from mistralai.client import Mistral

# Setup Logger
logger = logging.getLogger(__name__)

# Pinned OCR model: intentionally NOT the "mistral-ocr-latest" alias, so that
# a corpus is never processed with silently changing model versions.
# If Mistral retires this version, resolve_ocr_model() lists the OCR models
# that are currently available and lets the user pick a replacement.
DEFAULT_OCR_MODEL = "mistral-ocr-4-1"


class ModelUnavailableError(RuntimeError):
    """The requested OCR model does not exist (any more) at the Mistral API."""


# ============================================================================
# MODEL RESOLUTION (fallback when a pinned version is retired)
# ============================================================================

_PINNED_VERSION_RE = re.compile(r'^mistral-ocr-(\d+)-(\d+)$')


def _http_status(error: Exception) -> Optional[int]:
    """Extract the HTTP status code from a Mistral SDK error, if any."""
    status = getattr(error, 'status_code', None)
    if isinstance(status, int):
        return status
    match = re.search(r'Status (\d{3})', str(error))
    return int(match.group(1)) if match else None


def is_model_not_found_error(error: Exception) -> bool:
    """True if the API rejected the request because the model does not exist."""
    text = str(error)
    return 'invalid_model' in text or (
        _http_status(error) == 404 and 'model' in text.lower()
    )


def is_moving_alias(model_id: str) -> bool:
    """
    True for model ids that may silently point to a newer version later
    (e.g. 'mistral-ocr-latest', 'mistral-ocr-4'), False for fully pinned
    versions such as 'mistral-ocr-4-1' or dated ids such as 'mistral-ocr-2512'.
    """
    if model_id.endswith('-latest'):
        return True
    return re.fullmatch(r'mistral-ocr-\d', model_id) is not None


def list_available_ocr_models(client: Mistral) -> List[Dict[str, Any]]:
    """
    Query the Mistral API for all models that are currently available for OCR.

    Args:
        client: Initialized Mistral client

    Returns:
        List of dicts with 'id', 'aliases', 'pinned' (not a moving alias),
        'deprecation' (ISO date string or None) and 'deprecation_replacement',
        sorted with the newest fully pinned version first.
    """
    models = []
    for card in client.models.list().data:
        capabilities = getattr(card, 'capabilities', None)
        is_ocr = getattr(capabilities, 'ocr', False) or 'ocr' in card.id
        if not is_ocr:
            continue
        deprecation = getattr(card, 'deprecation', None)
        models.append({
            'id': card.id,
            'aliases': sorted(getattr(card, 'aliases', None) or []),
            'pinned': not is_moving_alias(card.id),
            'deprecation': deprecation.isoformat() if hasattr(deprecation, 'isoformat') else deprecation,
            'deprecation_replacement': getattr(card, 'deprecation_replacement_model', None),
        })

    def sort_key(m):
        match = _PINNED_VERSION_RE.match(m['id'])
        version = (int(match.group(1)), int(match.group(2))) if match else (-1, -1)
        return (not m['pinned'], -version[0], -version[1], m['id'])

    return sorted(models, key=sort_key)


def suggest_replacement_model(models: List[Dict[str, Any]]) -> Optional[str]:
    """
    Pick the default suggestion: the newest fully pinned, non-deprecated
    version ('mistral-ocr-X-Y'); otherwise the first pinned model.
    """
    candidates = [m for m in models if m['pinned'] and not m['deprecation']]
    for m in candidates:
        if _PINNED_VERSION_RE.match(m['id']):
            return m['id']
    return candidates[0]['id'] if candidates else None


def resolve_ocr_model(
    client: Mistral,
    requested: str,
    interactive: bool = True
) -> str:
    """
    Check that the configured OCR model exists; if it was retired, show the
    currently available OCR models and let the user choose a replacement.

    The pipeline never switches models silently: without an explicit choice
    (non-interactive run, or empty/invalid input) a ModelUnavailableError is
    raised, listing the available models.

    Args:
        client: Initialized Mistral client
        requested: Model id from .env / DEFAULT_OCR_MODEL
        interactive: Ask via input() (Jupyter shows an input box). If False,
            raise immediately when the model is unavailable.

    Returns:
        The model id to use (either `requested` or the user's choice).

    Raises:
        ModelUnavailableError: Model unavailable and no replacement chosen.
    """
    try:
        card = client.models.retrieve(model_id=requested)
        deprecation = getattr(card, 'deprecation', None)
        if deprecation:
            replacement = getattr(card, 'deprecation_replacement_model', None)
            logger.warning(
                f"Model {requested} is scheduled for deprecation on {deprecation}"
                + (f" (replacement: {replacement})" if replacement else "")
                + ". Finish the current corpus with it or switch before that date."
            )
        if is_moving_alias(requested):
            logger.warning(
                f"Model {requested} is a moving alias and may change without "
                f"notice. Pin a version (e.g. mistral-ocr-4-1) for reproducible corpora."
            )
        return requested
    except Exception as e:
        if not is_model_not_found_error(e):
            raise

    models = list_available_ocr_models(client)
    suggestion = suggest_replacement_model(models)

    lines = [
        f"OCR model '{requested}' is no longer available at the Mistral API.",
        "Currently available OCR models:",
    ]
    for idx, m in enumerate(models, 1):
        notes = []
        if not m['pinned']:
            notes.append('moving alias, not reproducible')
        if m['aliases']:
            notes.append('same as ' + ', '.join(m['aliases']))
        if m['deprecation']:
            notes.append(f"deprecated {m['deprecation']}")
        if m['id'] == suggestion:
            notes.append('SUGGESTED')
        lines.append(f"  [{idx}] {m['id']}" + (f"  ({'; '.join(notes)})" if notes else ""))
    message = "\n".join(lines)
    print(message)

    hint = (
        "Set MISTRAL_MODEL=<model id> in .env (or re-run and choose a model). "
        "Note: documents already processed with the old model keep their "
        "results; the model is recorded per document in *_metadata.json."
    )
    if not interactive or not models:
        raise ModelUnavailableError(f"{message}\n{hint}")

    try:
        answer = input(
            f"Choose a model by number or id"
            f"{f' [Enter = {suggestion}]' if suggestion else ''} (or 'q' to abort): "
        ).strip()
    except (EOFError, OSError):
        raise ModelUnavailableError(f"{message}\n{hint}")

    if answer == '' and suggestion:
        chosen = suggestion
    elif answer.isdigit() and 1 <= int(answer) <= len(models):
        chosen = models[int(answer) - 1]['id']
    elif answer in {m['id'] for m in models}:
        chosen = answer
    else:
        raise ModelUnavailableError(f"No valid model chosen ({answer!r}).\n{hint}")

    if is_moving_alias(chosen):
        logger.warning(f"Chosen model {chosen} is a moving alias (not reproducible).")
    logger.info(f"OCR model switched: {requested} -> {chosen} (user choice)")
    print(
        f"\n→ Using {chosen} for this session. "
        f"To make it permanent, set MISTRAL_MODEL={chosen} in .env."
    )
    return chosen


# ============================================================================
# PDF UTILITIES
# ============================================================================

# Limits for PDFs sent to the OCR endpoint. Mistral accepts documents up to
# 50 MB and 1000 pages. The docs do not say whether the 50 MB refer to the PDF
# or to its Base64 form; PDFs are kept below the limit with a safety margin.
API_MAX_PDF_BYTES = 50_000_000
MAX_PDF_MB = 45.0           # MiB (= 47.2 MB); larger PDFs are split
MAX_PDF_PAGES = 1000        # longer PDFs are split
MAX_PART_PAGES = 500        # pages per part when a PDF is split
LEGACY_CHUNK_PAGES = 500    # fixed part size up to version 2.1.0 ('_chunk{k}')


def get_pdf_info(pdf_path: str) -> Dict[str, Any]:
    """
    Ermittelt Informationen über eine PDF-Datei.

    Args:
        pdf_path: Pfad zur PDF-Datei

    Returns:
        Dict mit 'pages', 'size_mb', 'needs_split'
    """
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF nicht gefunden: {pdf_path}")

    size_mb = os.path.getsize(pdf_path) / (1024 * 1024)

    try:
        doc = fitz.open(pdf_path)
        page_count = len(doc)
        doc.close()

        # Prüfe ob Splitting nötig ist
        needs_split = size_mb > MAX_PDF_MB or page_count > MAX_PDF_PAGES

        return {
            'pages': page_count,
            'size_mb': round(size_mb, 2),
            'needs_split': needs_split
        }

    except Exception as e:
        logger.error(f"Fehler beim Lesen der PDF: {e}")
        raise ValueError(f"Ungültige PDF: {e}")


def split_pdf(
    pdf_path: str,
    output_dir: str,
    page_ranges: Optional[List[Tuple[int, int]]] = None,
    max_pages: Optional[int] = None,
    max_size_mb: Optional[float] = None
) -> List[Tuple[int, int, str]]:
    """
    Split a PDF into parts that respect both the page and the size limit.

    The first cut is estimated from the average page size; a part that still
    turns out too large is halved until it fits.

    Args:
        pdf_path: Path of the original PDF
        output_dir: Directory for the part files
        page_ranges: Page ranges to split (1-based, inclusive); default: all
            pages. Used to process only the pages that are still missing.
        max_pages: Maximum pages per part (default: MAX_PART_PAGES)
        max_size_mb: Maximum size per part in MiB (default: MAX_PDF_MB)

    Returns:
        List of (first_page, last_page, path), pages 1-based and inclusive

    Raises:
        FileNotFoundError: If the PDF does not exist
        ValueError: If a single page exceeds the API limit, or splitting fails
    """
    max_pages = max_pages or MAX_PART_PAGES
    max_size_mb = max_size_mb or MAX_PDF_MB
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF nicht gefunden: {pdf_path}")

    os.makedirs(output_dir, exist_ok=True)
    stem = Path(pdf_path).stem
    max_bytes = max_size_mb * 1024 * 1024
    parts: List[Tuple[int, int, str]] = []

    try:
        with fitz.open(pdf_path) as doc:
            total_pages = len(doc)
            bytes_per_page = os.path.getsize(pdf_path) / max(1, total_pages)
            step = max(1, min(max_pages, int(0.9 * max_bytes / bytes_per_page)))

            # Work list of ranges, processed front to back
            todo: List[Tuple[int, int]] = []
            for first, last in (page_ranges or [(1, total_pages)]):
                for start in range(first, last + 1, step):
                    todo.append((start, min(start + step - 1, last)))

            while todo:
                first, last = todo.pop(0)
                path = os.path.join(output_dir, f"{part_id(stem, first, last)}.pdf")
                with fitz.open() as part:
                    part.insert_pdf(doc, from_page=first - 1, to_page=last - 1)
                    # garbage=3 drops duplicate/unused objects copied along
                    part.save(path, garbage=3)
                size = os.path.getsize(path)

                if size > max_bytes and last > first:
                    os.remove(path)
                    middle = (first + last) // 2
                    todo[:0] = [(first, middle), (middle + 1, last)]
                    continue
                if size > API_MAX_PDF_BYTES:
                    os.remove(path)
                    raise ValueError(
                        f"Seite {first} ist allein {size / 1e6:.1f} MB groß "
                        f"(API-Limit: {API_MAX_PDF_BYTES / 1e6:.0f} MB). "
                        f"Bitte den Scan in geringerer Auflösung speichern."
                    )

                parts.append((first, last, path))
                logger.info(
                    f"Teil erstellt: {Path(path).name} ({size / 1024 / 1024:.1f} MB)"
                )

        logger.info(f"PDF aufgeteilt: {total_pages} Seiten, {len(parts)} Teile")
        return parts

    except Exception as e:
        logger.error(f"Fehler beim Splitten der PDF: {e}")
        raise ValueError(f"Splitting fehlgeschlagen: {e}") from e


# ============================================================================
# FILE ENCODING
# ============================================================================

def encode_file_to_base64(file_path: str) -> str:
    """
    Kodiert eine Datei als Base64-String.

    Args:
        file_path: Pfad zur Datei (PDF oder Bild)

    Returns:
        Base64-kodierter String

    Raises:
        FileNotFoundError: Wenn Datei nicht existiert
        ValueError: Bei Encoding-Fehler
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Datei nicht gefunden: {file_path}")

    try:
        with open(file_path, 'rb') as f:
            file_bytes = f.read()

        base64_str = base64.b64encode(file_bytes).decode('utf-8')
        logger.info(f"Datei kodiert: {len(file_bytes)} Bytes → {len(base64_str)} Zeichen Base64")

        return base64_str

    except Exception as e:
        raise ValueError(f"Fehler beim Kodieren der Datei: {e}")


def get_media_type(file_path: str) -> str:
    """
    Ermittelt den MIME-Type einer Datei basierend auf der Endung.

    Args:
        file_path: Pfad zur Datei

    Returns:
        MIME-Type String (z.B. 'application/pdf', 'image/jpeg')

    Raises:
        ValueError: Wenn Dateiformat nicht unterstützt
    """
    ext = Path(file_path).suffix.lower()

    mime_types = {
        '.pdf': 'application/pdf',
        '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg',
        '.png': 'image/png'
    }

    if ext not in mime_types:
        raise ValueError(f"Nicht unterstütztes Dateiformat: {ext}")

    return mime_types[ext]


# ============================================================================
# MISTRAL OCR API
# ============================================================================

def extract_page_confidence_scores(pages: List[Any]) -> Optional[List[Dict[str, Any]]]:
    """
    Extract API confidence scores from OCR response pages.

    Args:
        pages: List of page objects from the OCR response

    Returns:
        List of dicts per page with 'page' (1-based), 'average', 'minimum',
        and optionally 'words' (word-level scores, only if requested via
        confidence_scores_granularity='word'). None if the response
        contains no confidence scores.
    """
    scores = []
    for page in pages:
        cs = getattr(page, 'confidence_scores', None)
        if cs is None:
            continue
        entry = {
            'page': page.index + 1,
            'average': cs.average_page_confidence_score,
            'minimum': cs.minimum_page_confidence_score,
        }
        word_scores = getattr(cs, 'word_confidence_scores', None)
        if word_scores:
            entry['words'] = [
                w.model_dump() if hasattr(w, 'model_dump') else dict(w)
                for w in word_scores
            ]
        scores.append(entry)

    return scores if scores else None


def extract_page_blocks(pages: List[Any]) -> Optional[List[Dict[str, Any]]]:
    """
    Extract typed layout blocks (with bounding boxes) from OCR response pages.

    Blocks are only present if the request was made with include_blocks=True
    (OCR 4 or newer). Each block carries 'type' (e.g. title, text, caption,
    table), 'content' and bounding box coordinates.

    Args:
        pages: List of page objects from the OCR response

    Returns:
        List of dicts per page with 'page' (1-based), 'dimensions' and
        'blocks'. None if the response contains no blocks.
    """
    result = []
    for page in pages:
        blocks = getattr(page, 'blocks', None)
        if not blocks:
            continue
        dimensions = getattr(page, 'dimensions', None)
        result.append({
            'page': page.index + 1,
            'dimensions': dimensions.model_dump() if dimensions is not None else None,
            'blocks': [
                b.model_dump() if hasattr(b, 'model_dump') else dict(b)
                for b in blocks
            ],
        })

    return result if result else None


def summarize_api_confidence(
    page_scores: Optional[List[Dict[str, Any]]]
) -> Tuple[Optional[float], Optional[float], Optional[Dict[str, Any]]]:
    """
    Aggregate per-page API confidence scores into document-level values.

    Args:
        page_scores: Output of extract_page_confidence_scores() (or None)

    Returns:
        Tuple (average, minimum, metadata_block):
        - average: mean of per-page average scores
        - minimum: lowest per-page minimum score (worst page)
        - metadata_block: compact dict for _metadata.json with 'average',
          'minimum' and 'granularity' — per-page details are NOT included
          here (they go to the {pdf_id}_confidence.json sidecar, since the
          array dominates the metadata file for long documents)
        All three are None if page_scores is empty/None.
    """
    if not page_scores:
        return None, None, None

    average = sum(p['average'] for p in page_scores) / len(page_scores)
    minimum = min(p['minimum'] for p in page_scores)
    metadata_block = {
        'average': round(average, 4),
        'minimum': round(minimum, 4),
        'granularity': 'word' if any('words' in p for p in page_scores) else 'page',
    }
    return average, minimum, metadata_block


def process_pdf_with_ocr(
    pdf_path: str,
    api_key: str,
    model: str = DEFAULT_OCR_MODEL,
    include_images: bool = True,
    timeout: int = 120,
    confidence_granularity: Optional[str] = "page",
    include_blocks: bool = False
) -> Dict[str, Any]:
    """
    Verarbeitet eine PDF-Datei mit Mistral OCR API (OCR 4).

    Args:
        pdf_path: Pfad zur lokalen PDF-Datei oder URL
        api_key: Mistral API Key
        model: OCR-Modell (Default: gepinnt auf mistral-ocr-4-1)
        include_images: Embedded Images als Base64 zurückgeben
        timeout: Timeout in Sekunden
        confidence_granularity: 'page' (Default), 'word' oder None (aus).
            Steuert die API-eigenen Confidence-Scores (nur OCR 4+).
        include_blocks: Typisierte Layout-Blöcke mit Bounding Boxes
            zurückgeben (nur OCR 4+)

    Returns:
        Dict mit 'pages', 'model', 'usage', 'processing_time', 'total_pages',
        'confidence_scores' (oder None), 'blocks' (oder None)

    Raises:
        ValueError: Bei API-Fehlern oder ungültiger Datei
        FileNotFoundError: Wenn PDF-Datei nicht existiert
    """
    if confidence_granularity not in (None, 'page', 'word'):
        raise ValueError(
            f"Invalid confidence_granularity: {confidence_granularity!r} "
            f"(expected 'page', 'word' or None)"
        )

    start_time = time.time()

    # Prüfe ob Datei existiert (falls lokaler Pfad)
    if not pdf_path.startswith('http'):
        if not os.path.exists(pdf_path):
            raise FileNotFoundError(f"PDF nicht gefunden: {pdf_path}")

    try:
        # Initialisiere Mistral Client
        client = Mistral(api_key=api_key)

        # Bestimme Input-Typ
        if pdf_path.startswith('http'):
            # URL-basiert
            document_config = {
                "type": "document_url",
                "document_url": pdf_path
            }
            logger.info(f"Verarbeite Dokument von URL: {pdf_path}")
        else:
            # Local files go into the request itself as a Base64 data URI.
            # They are deliberately NOT uploaded via client.files.upload():
            # the Files API keeps a file until someone deletes it, and Zero
            # Data Retention does not cover it.
            media_type = get_media_type(pdf_path)
            data_uri = f"data:{media_type};base64,{encode_file_to_base64(pdf_path)}"
            if media_type == 'application/pdf':
                document_config = {"type": "document_url", "document_url": data_uri}
            else:
                document_config = {"type": "image_url", "image_url": data_uri}
            logger.info(f"Verarbeite lokale Datei: {Path(pdf_path).name}")

        # OCR API Call
        logger.info(
            f"Starte OCR mit Modell: {model} "
            f"(confidence: {confidence_granularity or 'off'}, blocks: {include_blocks})"
        )
        response = client.ocr.process(
            model=model,
            document=document_config,
            include_image_base64=include_images,
            confidence_scores_granularity=confidence_granularity,
            include_blocks=include_blocks
        )

        processing_time = time.time() - start_time

        # Extrahiere Ergebnisse
        # Response enthält: pages, model, usage_info
        actual_model = getattr(response, 'model', model)  # Fallback auf request model
        usage_info = getattr(response, 'usage_info', None)

        result = {
            'pages': response.pages,
            'model': actual_model,  # Tatsächlich verwendetes Modell (z.B. mistral-ocr-4-1)
            'usage': {
                'pages_processed': getattr(usage_info, 'pages_processed', len(response.pages)) if usage_info else len(response.pages),
                'document_size_bytes': getattr(usage_info, 'doc_size_bytes', 0) if usage_info else 0
            },
            'processing_time': processing_time,
            'total_pages': len(response.pages),
            'confidence_scores': extract_page_confidence_scores(response.pages),
            'blocks': extract_page_blocks(response.pages)
        }

        logger.info(
            f"OCR erfolgreich: {result['total_pages']} Seiten, "
            f"Modell: {actual_model}, "
            f"{result['usage']['document_size_bytes'] / 1024:.1f} KB, "
            f"{processing_time:.2f}s"
        )

        return result

    except Exception as e:
        logger.error(f"OCR API Fehler: {e}")
        if is_model_not_found_error(e):
            raise ModelUnavailableError(
                f"OCR model '{model}' is not available (retired?). Re-run "
                f"Cell 1 to choose a current model. API response: {e}"
            ) from e
        raise ValueError(f"API-Fehler: {e}") from e


def process_pdf_with_retry(
    pdf_path: str,
    api_key: str,
    model: str = DEFAULT_OCR_MODEL,
    max_retries: int = 5,
    base_delay: float = 2.0,
    **kwargs
) -> Dict[str, Any]:
    """
    Verarbeitet PDF mit Retry-Logic und Exponential Backoff.

    Args:
        pdf_path: Pfad zur PDF oder URL
        api_key: Mistral API Key
        model: OCR-Modell
        max_retries: Maximale Anzahl Versuche
        base_delay: Basis-Delay in Sekunden
        **kwargs: Weitere Parameter für process_pdf_with_ocr()

    Returns:
        Dict mit OCR-Ergebnissen

    Raises:
        ValueError: Wenn alle Versuche fehlschlagen
    """
    for attempt in range(max_retries):
        try:
            result = process_pdf_with_ocr(
                pdf_path=pdf_path,
                api_key=api_key,
                model=model,
                **kwargs
            )
            return result

        except ModelUnavailableError:
            # Retired/unknown model: retrying cannot help
            raise

        except Exception as e:
            error_str = str(e)
            status = _http_status(e)

            # Rate Limit Error (429)
            if status == 429 or (status is None and '429' in error_str):
                if attempt < max_retries - 1:
                    delay = base_delay * (2 ** attempt)
                    logger.warning(
                        f"Rate Limit erreicht (429), Versuch {attempt + 1}/{max_retries}. "
                        f"Warte {delay:.1f}s..."
                    )
                    time.sleep(delay)
                    continue

            # Server Error (500, 503)
            # (match the HTTP status, not the raw text: error bodies contain
            # internal codes like "1500" that would look like a 500)
            elif status in (500, 502, 503, 504) or (
                status is None and any(code in error_str for code in ['500', '503'])
            ):
                if attempt < max_retries - 1:
                    delay = base_delay * (2 ** attempt)
                    logger.warning(
                        f"Server-Fehler, Versuch {attempt + 1}/{max_retries}. "
                        f"Warte {delay:.1f}s..."
                    )
                    time.sleep(delay)
                    continue

            # Andere Fehler: Sofort abbrechen
            logger.error(f"API-Fehler (nicht wiederholbar): {e}")
            raise

    raise ValueError(f"Alle {max_retries} Versuche fehlgeschlagen")


# ============================================================================
# TEXT PROCESSING
# ============================================================================

def markdown_to_plaintext(markdown: str) -> str:
    """
    Konvertiert Markdown zu Plain Text.

    Args:
        markdown: Markdown-formatierter Text

    Returns:
        Plain Text ohne Markdown-Syntax
    """
    text = markdown

    # Entferne Markdown-Syntax
    text = re.sub(r'^#+\s+', '', text, flags=re.MULTILINE)  # Headers
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)  # Bold
    text = re.sub(r'\*(.+?)\*', r'\1', text)  # Italic
    text = re.sub(r'^\>\s+', '', text, flags=re.MULTILINE)  # Blockquotes
    text = re.sub(r'^\-\s+', '', text, flags=re.MULTILINE)  # Lists
    text = re.sub(r'^\d+\.\s+', '', text, flags=re.MULTILINE)  # Numbered lists
    text = re.sub(r'\[(.+?)\]\(.+?\)', r'\1', text)  # Links
    text = re.sub(r'---+', '', text)  # Horizontal rules

    return text.strip()


def extract_metadata_from_markdown(markdown: str) -> Dict[str, Any]:
    """
    Extrahiert strukturierte Metadaten aus Markdown-OCR-Output.

    Args:
        markdown: Markdown-formatierter OCR-Output

    Returns:
        Dict mit Metadaten (zeitschrift, ausgabe, seite, artikel, autoren, etc.)
    """
    metadata = {}

    # Strip the pipeline's own page separators ("# Seite N", inserted by
    # combine_pages_to_markdown) before extraction. Otherwise the first
    # separator is mistaken for the periodical title and the page-number
    # regex always matches "Seite 1".
    markdown = re.sub(r'^#\s+Seite\s+\d+\s*$\n?', '', markdown, flags=re.MULTILINE)

    # Zeitschriftentitel (erste H1)
    match = re.search(r'^#\s+(.+)$', markdown, re.MULTILINE)
    if match:
        metadata['zeitschrift'] = match.group(1).strip()

    # Ausgabe/Jahrgang
    match = re.search(r'(Jahrgang|Heft|Ausgabe|Nr\.?)\s*(\d+)', markdown, re.IGNORECASE)
    if match:
        metadata['ausgabe'] = match.group(0).strip()

    # Seitenzahl
    match = re.search(r'Seite\s*(\d+)', markdown, re.IGNORECASE)
    if match:
        metadata['seite'] = int(match.group(1))

    # Artikeltitel (alle H2 und H3)
    h2_titles = re.findall(r'^##\s+(.+)$', markdown, re.MULTILINE)
    h3_titles = re.findall(r'^###\s+(.+)$', markdown, re.MULTILINE)
    metadata['artikel'] = h2_titles + h3_titles

    # Autoren (verschiedene Muster)
    autoren = []
    # Muster: "Von [Name]" oder "Autor: [Name]"
    autoren.extend(re.findall(r'(?:Von|Autor|Author):\s*([A-ZÄÖÜ][^\n]+)', markdown))
    # Muster: Namenssignaturen am Ende
    autoren.extend(re.findall(r'\n\s*([A-ZÄÖÜ][a-zäöüß]+\s+[A-ZÄÖÜ][a-zäöüß]+)\s*$', markdown, re.MULTILINE))
    metadata['autoren'] = list(set(autoren))  # Duplikate entfernen

    # Fußnoten zählen
    metadata['fussnoten_anzahl'] = len(re.findall(r'^\d+\.\s+.+$', markdown, re.MULTILINE))

    # Tabellen erkennen
    table_lines = re.findall(r'^\|.+\|$', markdown, re.MULTILINE)
    metadata['tabellen_anzahl'] = len([l for l in table_lines if '---' not in l]) // 2  # Header + Rows

    # Wörter zählen
    plain_text = markdown_to_plaintext(markdown)
    metadata['word_count'] = len(plain_text.split())

    return metadata


def combine_pages_to_markdown(pages: List[Any]) -> str:
    """
    Kombiniert mehrere Seiten zu einem Markdown-Dokument.

    Args:
        pages: Liste von Page-Objekten aus OCR-Response

    Returns:
        Kombinierter Markdown-String
    """
    markdown_parts = []

    for page in pages:
        # Seitennummer als Trenner
        markdown_parts.append(f"# Seite {page.index + 1}\n")
        markdown_parts.append(page.markdown)
        markdown_parts.append("\n\n---\n\n")

    return "\n".join(markdown_parts)


# ============================================================================
# QUALITY ASSURANCE
# ============================================================================

def calculate_ocr_confidence(markdown: str, metadata: Dict[str, Any]) -> float:
    """
    Berechnet einen Confidence Score für OCR-Qualität (0.0-1.0).

    Args:
        markdown: OCR-Output in Markdown
        metadata: Extrahierte Metadaten

    Returns:
        Float zwischen 0.0 (schlecht) und 1.0 (gut)
    """
    score = 1.0

    # Penalty: Sehr kurzer Text (vermutlich Fehler)
    word_count = metadata.get('word_count', 0)
    if word_count < 50:
        score -= 0.3
    elif word_count < 150:
        score -= 0.1

    # Penalty: Keine Struktur erkannt
    if not metadata.get('artikel'):
        score -= 0.2

    # Penalty: Fehlende Metadaten
    if not metadata.get('zeitschrift') and not metadata.get('ausgabe'):
        score -= 0.1

    # Bonus: Strukturierte Elemente gefunden
    if metadata.get('artikel'):
        score += 0.1
    if metadata.get('fussnoten_anzahl', 0) > 0:
        score += 0.05
    if metadata.get('tabellen_anzahl', 0) > 0:
        score += 0.05

    # Penalty: Viele ungewöhnliche Zeichen (OCR-Artefakte)
    unusual_chars = len(re.findall(r'[^\w\s\.,;:!?\-äöüÄÖÜß()"\'\[\]]', markdown))
    if unusual_chars > 50:
        score -= 0.2

    return max(0.0, min(1.0, score))


def validate_ocr_output(markdown: str, metadata: Dict[str, Any]) -> List[str]:
    """
    Prüft OCR-Output auf häufige Probleme.

    Args:
        markdown: OCR-Output
        metadata: Metadaten

    Returns:
        Liste von Warnungen
    """
    warnings = []

    # Check: Leerer Output
    if not markdown.strip():
        warnings.append("ERROR: Leerer OCR-Output")

    # Check: Sehr kurzer Text
    word_count = metadata.get('word_count', 0)
    if word_count < 20:
        warnings.append(f"WARN: Sehr wenig Text ({word_count} Wörter)")

    # Check: Keine Struktur erkannt
    if '##' not in markdown and '**' not in markdown:
        warnings.append("WARN: Keine Strukturelemente erkannt")

    # Check: Markdown-Syntax-Fehler
    if markdown.count('**') % 2 != 0:
        warnings.append("WARN: Ungepaartes ** in Markdown")

    # Check: Ungewöhnlich viele Leerzeilen
    empty_lines = len(re.findall(r'\n\s*\n\s*\n', markdown))
    if empty_lines > 20:
        warnings.append(f"WARN: Viele Leerzeilen ({empty_lines}), mögliche Strukturprobleme")

    return warnings


# ============================================================================
# DATABASE / TRACKING
# ============================================================================

def init_tracking_database(db_path: str):
    """
    Initialisiert SQLite-Datenbank für Fortschrittsverfolgung.

    Args:
        db_path: Pfad zur SQLite-Datenbankdatei
    """
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ocr_progress (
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
            )
        """)

        # Migration for databases created by the v1 pipeline: add the new
        # confidence columns if they are missing (CREATE TABLE IF NOT EXISTS
        # does not alter existing tables).
        existing_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(ocr_progress)")
        }
        for column in ('confidence_heuristic', 'api_confidence_min'):
            if column not in existing_columns:
                conn.execute(f"ALTER TABLE ocr_progress ADD COLUMN {column} REAL")
                logger.info(f"Migrated tracking DB: added column '{column}'")

        conn.commit()

    logger.info(f"Tracking-Datenbank initialisiert: {db_path}")


def mark_pdf_processing(db_path: str, pdf_id: str, source_file: str, total_pages: int):
    """
    Markiert eine PDF als 'processing' in der Datenbank.
    """
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            INSERT OR REPLACE INTO ocr_progress
            (pdf_id, source_file, total_pages, status, processing_start, updated_at)
            VALUES (?, ?, ?, 'processing', ?, ?)
        """, (pdf_id, source_file, total_pages, datetime.now(), datetime.now()))
        conn.commit()


def mark_pdf_completed(
    db_path: str,
    pdf_id: str,
    output_path_md: str,
    output_path_txt: str,
    metadata: Dict[str, Any],
    confidence: float,
    warnings: List[str],
    processing_duration: float,
    api_pages: int,
    api_bytes: int,
    confidence_heuristic: Optional[float] = None,
    api_confidence_min: Optional[float] = None
):
    """
    Markiert eine PDF als 'completed' mit allen Ergebnissen.

    Args:
        confidence: Primary confidence score. API average page confidence
            if available, otherwise the local heuristic score.
        confidence_heuristic: Local heuristic score (kept for comparison
            between v1 heuristic and OCR 4 API scores).
        api_confidence_min: Minimum page confidence reported by the API
            (worst page of the document; useful for flagging bad scans).
    """
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            UPDATE ocr_progress SET
                status = 'completed',
                output_path_md = ?,
                output_path_txt = ?,
                metadata_json = ?,
                confidence = ?,
                confidence_heuristic = ?,
                api_confidence_min = ?,
                warnings = ?,
                processing_end = ?,
                processing_duration_sec = ?,
                api_pages_used = ?,
                api_bytes_used = ?,
                updated_at = ?
            WHERE pdf_id = ?
        """, (
            output_path_md,
            output_path_txt,
            json.dumps(metadata, ensure_ascii=False),
            confidence,
            confidence_heuristic,
            api_confidence_min,
            json.dumps(warnings),
            datetime.now(),
            processing_duration,
            api_pages,
            api_bytes,
            datetime.now(),
            pdf_id
        ))
        conn.commit()


def mark_pdf_error(db_path: str, pdf_id: str, error_message: str):
    """
    Markiert eine PDF als 'error' mit Fehlermeldung.
    """
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            UPDATE ocr_progress SET
                status = 'error',
                error_message = ?,
                processing_end = ?,
                updated_at = ?
            WHERE pdf_id = ?
        """, (error_message, datetime.now(), datetime.now(), pdf_id))
        conn.commit()


def get_processed_pdfs(db_path: str) -> set:
    """
    Holt alle bereits verarbeiteten PDF-IDs.

    Returns:
        Set von pdf_ids mit Status 'completed'
    """
    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute("SELECT pdf_id FROM ocr_progress WHERE status = 'completed'")
        return {row[0] for row in cursor.fetchall()}


def get_processing_stats(db_path: str) -> Dict[str, Any]:
    """
    Berechnet Statistiken über die Verarbeitung.

    Returns:
        Dict mit total, completed, error, avg_duration, avg_confidence
    """
    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute("""
            SELECT
                COUNT(*) as total,
                SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) as completed,
                SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) as error,
                AVG(CASE WHEN status = 'completed' THEN processing_duration_sec END) as avg_duration,
                AVG(CASE WHEN status = 'completed' THEN confidence END) as avg_confidence,
                SUM(CASE WHEN status = 'completed' THEN api_pages_used ELSE 0 END) as total_pages,
                SUM(CASE WHEN status = 'completed' THEN api_bytes_used ELSE 0 END) as total_bytes
            FROM ocr_progress
        """)
        row = cursor.fetchone()

        return {
            'total': row[0] or 0,
            'completed': row[1] or 0,
            'error': row[2] or 0,
            'pending': row[0] - (row[1] or 0) - (row[2] or 0),
            'avg_duration_sec': round(row[3], 2) if row[3] else 0,
            'avg_confidence': round(row[4], 3) if row[4] else 0,
            'total_pages': row[5] or 0,
            'total_bytes': row[6] or 0,
            'estimated_cost_usd': (row[5] or 0) * 0.004  # $4 per 1000 pages (OCR 4)
        }


# ============================================================================
# FILE PREPARATION
# ============================================================================

def part_id(file_id: str, first_page: int, last_page: int) -> str:
    """Tracking id of one part of a split PDF, e.g. 'Name_p0001-0120'."""
    return f"{file_id}_p{first_page:04d}-{last_page:04d}"


def parse_part_id(pdf_id: str) -> Optional[Tuple[str, int, int]]:
    """
    Split a part id into (file_id, first_page, last_page), pages 1-based and
    inclusive. Returns None if pdf_id is not a part id.

    Also understands the ids written up to version 2.1.0 ('Name_chunk2'):
    those parts always had LEGACY_CHUNK_PAGES pages, so the last page is an
    upper bound that may lie beyond the end of the document.
    """
    match = re.match(r'^(.+)_p(\d{4,})-(\d{4,})$', pdf_id)
    if match:
        return match.group(1), int(match.group(2)), int(match.group(3))
    match = re.match(r'^(.+)_chunk(\d+)$', pdf_id)
    if match:
        k = int(match.group(2))
        return match.group(1), (k - 1) * LEGACY_CHUNK_PAGES + 1, k * LEGACY_CHUNK_PAGES
    return None


def missing_page_ranges(
    file_id: str,
    total_pages: int,
    processed_ids: Iterable[str]
) -> List[Tuple[int, int]]:
    """
    Page ranges (1-based, inclusive) of a file that no completed part covers.
    Empty list = the file is fully processed.
    """
    processed_ids = set(processed_ids)
    if file_id in processed_ids:
        return []

    covered = set()
    for pdf_id in processed_ids:
        part = parse_part_id(pdf_id)
        if part and part[0] == file_id:
            covered.update(range(part[1], min(part[2], total_pages) + 1))

    ranges: List[Tuple[int, int]] = []
    for page in range(1, total_pages + 1):
        if page in covered:
            continue
        if ranges and ranges[-1][1] == page - 1:
            ranges[-1] = (ranges[-1][0], page)
        else:
            ranges.append((page, page))
    return ranges


def is_file_processed(file_path: str, processed_ids: Iterable[str]) -> bool:
    """
    True if a file needs no further OCR: either the file itself is completed,
    or completed parts cover all of its pages.
    """
    file_id = Path(file_path).stem
    if file_id in processed_ids:
        return True
    if Path(file_path).suffix.lower() != '.pdf':
        return False
    # Only open the PDF if there is at least one completed part of it
    if not any((parse_part_id(i) or ('',))[0] == file_id for i in processed_ids):
        return False
    return not missing_page_ranges(file_id, get_pdf_info(file_path)['pages'], processed_ids)


def prepare_file_for_ocr(
    file_path: str,
    temp_dir: str,
    processed_ids: Iterable[str] = ()
) -> List[Tuple[str, str]]:
    """
    Prepare a file for OCR; large PDFs are split into parts.

    Args:
        file_path: Path of the original file
        temp_dir: Directory for temporary part files
        processed_ids: Completed tracking ids. Pages covered by completed
            parts (e.g. from an interrupted run) are left out.

    Returns:
        List of (tracking_id, path) to process: the original file, or the
        parts that are still missing
    """
    file_id = Path(file_path).stem
    ext = Path(file_path).suffix.lower()

    # Bilder: Keine Vorbereitung nötig
    if ext in ['.jpg', '.jpeg', '.png']:
        return [(file_id, file_path)]

    if ext != '.pdf':
        raise ValueError(f"Nicht unterstütztes Dateiformat: {ext}")

    pdf_info = get_pdf_info(file_path)
    missing = missing_page_ranges(file_id, pdf_info['pages'], processed_ids)
    if not missing:
        return []

    partly_done = missing != [(1, pdf_info['pages'])]
    if not pdf_info['needs_split'] and not partly_done:
        logger.info(
            f"PDF {Path(file_path).name}: "
            f"{pdf_info['pages']} Seiten, {pdf_info['size_mb']} MB - OK"
        )
        return [(file_id, file_path)]

    logger.info(
        f"PDF {Path(file_path).name} wird aufgeteilt: "
        f"{pdf_info['pages']} Seiten, {pdf_info['size_mb']} MB"
        + (f", noch offen: {missing}" if partly_done else "")
    )
    parts = split_pdf(file_path, temp_dir, page_ranges=missing)
    return [(part_id(file_id, first, last), path) for first, last, path in parts]


# ============================================================================
# FILE I/O
# ============================================================================

def save_ocr_results(
    pdf_id: str,
    markdown: str,
    plain_text: str,
    metadata: Dict[str, Any],
    output_dir: str
) -> Tuple[str, str]:
    """
    Speichert OCR-Ergebnisse als .md und .txt Dateien.

    Args:
        pdf_id: Eindeutige PDF-ID (wird als Dateiname verwendet)
        markdown: Markdown-formatierter Text
        plain_text: Plain Text
        metadata: Metadaten-Dict
        output_dir: Ausgabeverzeichnis

    Returns:
        Tuple (md_path, txt_path)
    """
    os.makedirs(output_dir, exist_ok=True)

    # Markdown-Datei
    md_path = os.path.join(output_dir, f"{pdf_id}.md")
    with open(md_path, 'w', encoding='utf-8') as f:
        f.write(markdown)

    # Plain Text-Datei
    txt_path = os.path.join(output_dir, f"{pdf_id}.txt")
    with open(txt_path, 'w', encoding='utf-8') as f:
        f.write(plain_text)

    # Metadaten-JSON
    json_path = os.path.join(output_dir, f"{pdf_id}_metadata.json")
    with open(json_path, 'w', encoding='utf-8') as f:
        json.dump(metadata, f, ensure_ascii=False, indent=2)

    logger.info(f"OCR-Ergebnisse gespeichert: {pdf_id}")

    return md_path, txt_path


def save_sidecar_json(
    pdf_id: str,
    suffix: str,
    data: Any,
    output_dir: str
) -> str:
    """
    Save auxiliary OCR data as a JSON sidecar file next to the main outputs.

    Used for block data (``{pdf_id}_blocks.json``) and per-page confidence
    scores incl. optional word-level details (``{pdf_id}_confidence.json``),
    which are kept out of ``_metadata.json`` to keep that file small.

    Args:
        pdf_id: Unique PDF id (used as file name stem)
        suffix: Sidecar suffix without extension (e.g. 'blocks', 'confidence')
        data: JSON-serializable payload
        output_dir: Output directory

    Returns:
        Path of the written JSON file
    """
    os.makedirs(output_dir, exist_ok=True)

    sidecar_path = os.path.join(output_dir, f"{pdf_id}_{suffix}.json")
    with open(sidecar_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    logger.info(f"Sidecar gespeichert: {Path(sidecar_path).name}")
    return sidecar_path


def discover_pdfs(input_dir: str) -> List[Dict[str, Any]]:
    """
    Findet alle PDF-Dateien im Input-Verzeichnis.

    Args:
        input_dir: Pfad zum Input-Verzeichnis

    Returns:
        Liste von Dicts mit {'path', 'filename', 'size_mb'}
    """
    pdfs = []

    for root, dirs, files in os.walk(input_dir):
        for filename in files:
            if filename.lower().endswith('.pdf'):
                file_path = os.path.join(root, filename)
                size_mb = os.path.getsize(file_path) / (1024 * 1024)

                pdfs.append({
                    'path': file_path,
                    'filename': filename,
                    'size_mb': round(size_mb, 2)
                })

    logger.info(f"Gefunden: {len(pdfs)} PDF-Dateien in {input_dir}")
    return pdfs


# ============================================================================
# MAIN WORKFLOW FUNCTION
# ============================================================================

def process_single_pdf(
    pdf_id: str,
    pdf_path: str,
    api_key: str,
    output_dir: str,
    db_path: str,
    model: str = DEFAULT_OCR_MODEL,
    delay_seconds: float = 2.0,
    **kwargs
) -> Dict[str, Any]:
    """
    Vollständige Verarbeitung einer einzelnen PDF.

    Args:
        pdf_id: Eindeutige ID für diese PDF
        pdf_path: Pfad zur PDF oder URL
        api_key: Mistral API Key
        output_dir: Ausgabeverzeichnis
        db_path: Pfad zur Tracking-Datenbank
        model: OCR-Modell (Default: gepinnt auf mistral-ocr-4-1)
        delay_seconds: Delay vor API-Call
        **kwargs: Weitere Parameter für API-Call, insbesondere
            confidence_granularity ('page'/'word'/None) und
            include_blocks (bool)

    Returns:
        Dict mit Verarbeitungsergebnissen
    """
    start_time = time.time()

    try:
        # Markiere als processing
        mark_pdf_processing(db_path, pdf_id, pdf_path, total_pages=0)  # Pages unknown vor OCR

        # Rate Limiting Delay
        time.sleep(delay_seconds)

        # OCR mit Retry
        result = process_pdf_with_retry(
            pdf_path=pdf_path,
            api_key=api_key,
            model=model,
            **kwargs
        )

        # Kombiniere Seiten zu Markdown
        full_markdown = combine_pages_to_markdown(result['pages'])
        plain_text = markdown_to_plaintext(full_markdown)

        # Extrahiere Metadaten
        metadata = extract_metadata_from_markdown(full_markdown)
        metadata['total_pages'] = result['total_pages']
        metadata['model'] = result['model']  # Tatsächlich verwendetes Modell
        metadata['api_usage'] = result['usage']

        # Quality Checks: heuristic score is always computed (kept for
        # comparison), API scores take precedence as primary confidence.
        confidence_heuristic = calculate_ocr_confidence(full_markdown, metadata)
        warnings = validate_ocr_output(full_markdown, metadata)

        page_scores = result.get('confidence_scores')
        api_confidence_avg, api_confidence_min, api_confidence_block = (
            summarize_api_confidence(page_scores)
        )
        if api_confidence_block:
            metadata['api_confidence'] = api_confidence_block
        metadata['confidence_heuristic'] = confidence_heuristic

        confidence = api_confidence_avg if api_confidence_avg is not None else confidence_heuristic

        # Speichere Ergebnisse
        md_path, txt_path = save_ocr_results(
            pdf_id=pdf_id,
            markdown=full_markdown,
            plain_text=plain_text,
            metadata=metadata,
            output_dir=output_dir
        )

        # Sidecars: blocks and per-page/word confidence scores are kept out
        # of _metadata.json because they can get large (500-page chunks).
        if result.get('blocks'):
            save_sidecar_json(pdf_id, 'blocks', result['blocks'], output_dir)
        if page_scores:
            save_sidecar_json(pdf_id, 'confidence', page_scores, output_dir)

        # Update Database
        processing_duration = time.time() - start_time
        mark_pdf_completed(
            db_path=db_path,
            pdf_id=pdf_id,
            output_path_md=md_path,
            output_path_txt=txt_path,
            metadata=metadata,
            confidence=confidence,
            warnings=warnings,
            processing_duration=processing_duration,
            api_pages=result['usage']['pages_processed'],
            api_bytes=0,  # Nicht verfügbar
            confidence_heuristic=confidence_heuristic,
            api_confidence_min=api_confidence_min
        )

        confidence_source = 'api' if api_confidence_avg is not None else 'heuristic'
        logger.info(
            f"✓ PDF {pdf_id} verarbeitet: "
            f"{result['total_pages']} Seiten, "
            f"{metadata.get('word_count', 0)} Wörter, "
            f"Confidence {confidence:.2f} ({confidence_source}), "
            f"{processing_duration:.1f}s"
        )

        return {
            'pdf_id': pdf_id,
            'success': True,
            'total_pages': result['total_pages'],
            'confidence': confidence,
            'confidence_heuristic': confidence_heuristic,
            'api_confidence_min': api_confidence_min,
            'warnings': warnings,
            'metadata': metadata,
            'processing_time': processing_duration
        }

    except Exception as e:
        logger.error(f"✗ Fehler bei PDF {pdf_id}: {e}")
        mark_pdf_error(db_path, pdf_id, str(e))

        # A retired model would fail every remaining file the same way:
        # stop the batch instead (status 'error' -> retried on the next run)
        if isinstance(e, ModelUnavailableError):
            raise

        return {
            'pdf_id': pdf_id,
            'success': False,
            'error': str(e)
        }


# ============================================================================
# CLEANUP / STORAGE MANAGEMENT
# ============================================================================

def cleanup_temp_files(temp_dir: str, dry_run: bool = False) -> Dict[str, Any]:
    """
    Löscht temporäre PDF-Chunk-Dateien aus dem Temp-Verzeichnis.

    Diese Funktion räumt Split-PDFs auf, die nach erfolgreicher OCR-Verarbeitung
    nicht mehr benötigt werden. Die SQLite-Datenbank bleibt erhalten.

    Args:
        temp_dir: Pfad zum Temp-Verzeichnis (z.B. 'data/tracking/pdf_chunks')
        dry_run: Wenn True, zeigt nur was gelöscht würde (ohne zu löschen)

    Returns:
        Dict mit Statistiken: {
            'files_found': int,
            'files_deleted': int,
            'space_freed_mb': float,
            'deleted_files': list
        }
    """
    if not os.path.exists(temp_dir):
        logger.warning(f"Temp-Verzeichnis existiert nicht: {temp_dir}")
        return {
            'files_found': 0,
            'files_deleted': 0,
            'space_freed_mb': 0.0,
            'deleted_files': []
        }

    # Finde alle PDF-Chunks
    chunk_files = []
    total_size_bytes = 0

    for root, dirs, files in os.walk(temp_dir):
        for filename in files:
            if filename.lower().endswith('.pdf'):
                file_path = os.path.join(root, filename)
                file_size = os.path.getsize(file_path)
                chunk_files.append({
                    'path': file_path,
                    'name': filename,
                    'size_mb': file_size / (1024 * 1024)
                })
                total_size_bytes += file_size

    total_size_mb = total_size_bytes / (1024 * 1024)

    # Dry Run: Zeige nur was gelöscht würde
    if dry_run:
        logger.info(f"DRY RUN: {len(chunk_files)} Chunk-Dateien gefunden ({total_size_mb:.2f} MB)")
        for chunk in chunk_files:
            logger.info(f"  Würde löschen: {chunk['name']} ({chunk['size_mb']:.2f} MB)")

        return {
            'files_found': len(chunk_files),
            'files_deleted': 0,
            'space_freed_mb': 0.0,
            'deleted_files': []
        }

    # Tatsächliches Löschen
    deleted_files = []
    for chunk in chunk_files:
        try:
            os.remove(chunk['path'])
            deleted_files.append(chunk['name'])
            logger.info(f"Gelöscht: {chunk['name']} ({chunk['size_mb']:.2f} MB)")
        except Exception as e:
            logger.error(f"Fehler beim Löschen von {chunk['name']}: {e}")

    logger.info(
        f"Cleanup abgeschlossen: {len(deleted_files)}/{len(chunk_files)} Dateien gelöscht, "
        f"{total_size_mb:.2f} MB freigegeben"
    )

    return {
        'files_found': len(chunk_files),
        'files_deleted': len(deleted_files),
        'space_freed_mb': total_size_mb,
        'deleted_files': deleted_files
    }


def get_storage_stats(project_root: str) -> Dict[str, Any]:
    """
    Berechnet Speicherplatz-Statistiken für das Projekt.

    Args:
        project_root: Pfad zum Projekt-Root-Verzeichnis

    Returns:
        Dict mit Größen in MB für verschiedene Ordner
    """
    stats = {}

    dirs_to_check = {
        'input': 'data/input',
        'output': 'data/output',
        'tracking': 'data/tracking',
        'chunks': 'data/tracking/pdf_chunks',
        'database': 'data/tracking/ocr_progress.db'
    }

    for key, rel_path in dirs_to_check.items():
        full_path = os.path.join(project_root, rel_path)

        if not os.path.exists(full_path):
            stats[key] = 0.0
            continue

        # Für Dateien
        if os.path.isfile(full_path):
            stats[key] = os.path.getsize(full_path) / (1024 * 1024)
        # Für Verzeichnisse
        else:
            total_size = 0
            for root, dirs, files in os.walk(full_path):
                for filename in files:
                    file_path = os.path.join(root, filename)
                    try:
                        total_size += os.path.getsize(file_path)
                    except:
                        pass
            stats[key] = total_size / (1024 * 1024)

    # Gesamtgröße berechnen
    stats['total'] = sum(stats.values())

    return stats


if __name__ == "__main__":
    # Beispiel-Verwendung
    print("OCR-Zeitschriften-Mistral Utils")
    print("Importiere dieses Modul in einem Jupyter Notebook:")
    print("  from utils import *")
