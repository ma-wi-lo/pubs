#!/usr/bin/env python3
"""
Bestand im Mistral-Workspace (Files-API) sichten und auf Wunsch löschen.

Aufruf aus dem Projektordner (dort, wo die .env liegt):

    python mistral_files.py              # nur auflisten, Inventar als CSV sichern
    python mistral_files.py --delete     # Dateien mit purpose "ocr" löschen (mit Rückfrage)
    python mistral_files.py --delete --all-purposes   # auch andere Dateitypen löschen

Ohne --delete wird nichts verändert. Jeder Lauf schreibt ein Inventar nach
data/tracking/mistral_files_<Zeitstempel>.csv, ein Löschlauf zusätzlich ein
Protokoll mit dem Ergebnis je Datei.
"""
import argparse
import csv
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from mistralai.client import Mistral  # SDK v2 (mistralai>=2.7.0)

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "data" / "tracking"
PAGE_SIZE = 100


def fetch_all(client):
    """Alle Dateien des Workspace holen (seitenweise)."""
    files, page = [], 0
    while True:
        resp = client.files.list(page=page, page_size=PAGE_SIZE)
        batch = list(getattr(resp, "data", None) or [])
        files.extend(batch)
        if len(batch) < PAGE_SIZE:
            return files
        page += 1


def as_row(f):
    created = getattr(f, "created_at", None)
    try:
        created_iso = datetime.fromtimestamp(int(created), tz=timezone.utc).isoformat()
    except (TypeError, ValueError):
        created_iso = str(created or "")
    size = getattr(f, "size_bytes", None)
    if size is None:
        size = getattr(f, "bytes", None)
    return {
        "id": getattr(f, "id", ""),
        "filename": getattr(f, "filename", ""),
        "purpose": str(getattr(f, "purpose", "") or ""),
        "bytes": size if size is not None else "",
        "created_utc": created_iso,
        "source": str(getattr(f, "source", "") or ""),
    }


def write_csv(path, rows, extra=()):
    fields = ["id", "filename", "purpose", "bytes", "created_utc", "source", *extra]
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, delimiter=";")
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--delete", action="store_true", help="Dateien nach Rückfrage löschen")
    ap.add_argument("--all-purposes", action="store_true", help="nicht nur purpose=ocr löschen")
    args = ap.parse_args()

    load_dotenv(ROOT / ".env")
    key = os.getenv("MISTRAL_API_KEY")
    if not key:
        sys.exit("MISTRAL_API_KEY fehlt (.env im Projektordner).")
    client = Mistral(api_key=key)

    rows = [as_row(f) for f in fetch_all(client)]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    inventory = OUT_DIR / f"mistral_files_{stamp}.csv"
    write_csv(inventory, rows)

    total_mb = sum(int(r["bytes"] or 0) for r in rows) / 1e6
    by_purpose = {}
    for r in rows:
        by_purpose[r["purpose"]] = by_purpose.get(r["purpose"], 0) + 1
    print(f"{len(rows)} Dateien, {total_mb:.1f} MB im Workspace")
    for p, n in sorted(by_purpose.items()):
        print(f"  purpose={p or '(leer)'}: {n}")
    dates = sorted(r["created_utc"] for r in rows if r["created_utc"])
    if dates:
        print(f"  älteste: {dates[0]}  jüngste: {dates[-1]}")
    print(f"Inventar gesichert: {inventory}")

    if not args.delete:
        return

    targets = rows if args.all_purposes else [r for r in rows if "ocr" in r["purpose"].lower()]
    if not targets:
        print("Nichts zu löschen.")
        return
    print(f"\n{len(targets)} Dateien werden bei Mistral endgültig gelöscht.")
    if input("Zum Bestätigen LOESCHEN eingeben: ").strip() != "LOESCHEN":
        print("Abgebrochen, nichts gelöscht.")
        return

    ok = 0
    for r in targets:
        try:
            client.files.delete(file_id=r["id"])
            r["result"] = "deleted"
            ok += 1
        except Exception as e:  # weiterlaufen, Fehler protokollieren
            r["result"] = f"ERROR: {e}"
    log = OUT_DIR / f"mistral_files_{stamp}_geloescht.csv"
    write_csv(log, targets, extra=("result",))
    print(f"{ok}/{len(targets)} gelöscht. Protokoll: {log}")

    remaining = fetch_all(client)
    print(f"Kontrolle: noch {len(remaining)} Dateien im Workspace.")


if __name__ == "__main__":
    main()
