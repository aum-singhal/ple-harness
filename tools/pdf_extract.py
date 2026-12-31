#!/usr/bin/env python3
"""Text-first PDF text and table extractor for engineering documents.

Tries `pymupdf` (fitz) first, then `pdfplumber`, then `pypdf`/`PyPDF2`, and
finally the `pdftotext` CLI if installed. Designed to run offline inside PLE
task containers without network access.

Usage:
  python3 pdf_extract.py <file.pdf> [--pages 1-5,8] [--tables]
      [--max-chars 50000] [--out <output.txt>]
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys


def parse_pages(spec: str | None, total: int) -> list[int]:
  """Parses a 1-indexed page selection like '1-3,5,8-' into 0-indexed ints."""
  if not spec or not spec.strip():
    return list(range(total))
  pages: list[int] = []
  seen: set[int] = set()
  for part in spec.split(","):
    part = part.strip()
    if not part:
      continue
    if "-" in part:
      left, right = part.split("-", 1)
      start = int(left.strip()) if left.strip() else 1
      end = int(right.strip()) if right.strip() else total
      if end < start:
        start, end = end, start
      rng = range(max(1, start), min(total, end) + 1)
    else:
      p = int(part)
      rng = range(p, p + 1) if 1 <= p <= total else range(0)
    for p in rng:
      idx = p - 1
      if idx not in seen:
        seen.add(idx)
        pages.append(idx)
  return pages


def _format_table(rows: list[list[object]]) -> str:
  lines = []
  for row in rows:
    cells = [
        "" if c is None else " ".join(str(c).splitlines()).strip() for c in row
    ]
    lines.append(" | ".join(cells))
  return "\n".join(lines)


def _extract_pymupdf(
    path: str, page_spec: str | None, want_tables: bool
) -> tuple[int, list[str]]:
  try:
    import pymupdf as fitz  # type: ignore[import-not-found]
  except ImportError:
    import fitz  # type: ignore[import-not-found]

  doc = fitz.open(path)
  try:
    total = len(doc)
    indices = parse_pages(page_spec, total)
    chunks: list[str] = []
    for idx in indices:
      page = doc[idx]
      rect = page.rect
      header = (
          f"=== Page {idx + 1}/{total}"
          f" ({rect.width:.0f}x{rect.height:.0f} pt) ==="
      )
      text = page.get_text("text") or ""
      parts = [header, text.strip()]
      if len(text.strip()) < 40:
        parts.append(
            "[NOTE: Very little embedded text on this page; it may be a"
            " scanned/vector drawing. Use pdf_crop.py to inspect visually or"
            " OCR if available.]"
        )
      if want_tables and hasattr(page, "find_tables"):
        try:
          tables = page.find_tables()
          for ti, tbl in enumerate(tables.tables, 1):
            rows = tbl.extract()
            if rows:
              parts.append(f"--- Table {ti} (page {idx + 1}) ---")
              parts.append(_format_table(rows))
        except Exception as exc:  # pragma: no cover - optional API variations
          parts.append(f"[table extraction warning: {exc}]")
      chunks.append("\n".join(p for p in parts if p))
    return total, chunks
  finally:
    doc.close()


def _extract_pdfplumber(
    path: str, page_spec: str | None, want_tables: bool
) -> tuple[int, list[str]]:
  import pdfplumber  # type: ignore[import-not-found]

  with pdfplumber.open(path) as pdf:
    total = len(pdf.pages)
    indices = parse_pages(page_spec, total)
    chunks: list[str] = []
    for idx in indices:
      page = pdf.pages[idx]
      header = (
          f"=== Page {idx + 1}/{total}"
          f" ({float(page.width):.0f}x{float(page.height):.0f} pt) ==="
      )
      text = page.extract_text() or ""
      parts = [header, text.strip()]
      if len(text.strip()) < 40:
        parts.append(
            "[NOTE: Very little embedded text on this page; it may be a"
            " scanned/vector drawing.]"
        )
      if want_tables:
        for ti, rows in enumerate(page.extract_tables() or [], 1):
          if rows:
            parts.append(f"--- Table {ti} (page {idx + 1}) ---")
            parts.append(_format_table(rows))
      chunks.append("\n".join(p for p in parts if p))
    return total, chunks


def _extract_pypdf(
    path: str, page_spec: str | None, want_tables: bool
) -> tuple[int, list[str]]:
  try:
    from pypdf import PdfReader  # type: ignore[import-not-found]
  except ImportError:
    from PyPDF2 import PdfReader  # type: ignore[import-not-found]

  reader = PdfReader(path)
  total = len(reader.pages)
  indices = parse_pages(page_spec, total)
  chunks: list[str] = []
  for idx in indices:
    page = reader.pages[idx]
    box = page.mediabox
    header = (
        f"=== Page {idx + 1}/{total}"
        f" ({float(box.width):.0f}x{float(box.height):.0f} pt) ==="
    )
    text = page.extract_text() or ""
    parts = [header, text.strip()]
    if want_tables:
      parts.append(
          "[table extraction unavailable via pypdf; install pdfplumber or"
          " pymupdf]"
      )
    chunks.append("\n".join(p for p in parts if p))
  return total, chunks


def _extract_pdftotext(
    path: str, page_spec: str | None
) -> tuple[int, list[str]]:
  exe = shutil.which("pdftotext")
  if not exe:
    raise RuntimeError(
        "No PDF extractor available (checked pymupdf, pdfplumber, pypdf,"
        " PyPDF2, pdftotext)"
    )
  args = [exe, "-layout", path, "-"]
  if page_spec and "-" in page_spec and "," not in page_spec:
    left, right = page_spec.split("-", 1)
    if left.strip().isdigit():
      args[1:1] = ["-f", left.strip()]
    if right.strip().isdigit():
      args[1:1] = ["-l", right.strip()]
  proc = subprocess.run(
      args, capture_output=True, text=True, check=False, timeout=120
  )
  if proc.returncode != 0:
    raise RuntimeError(f"pdftotext failed ({proc.returncode}): {proc.stderr}")
  pages = [p.strip() for p in proc.stdout.split("\f")]
  if pages and not pages[-1]:
    pages.pop()
  return len(pages), [
      f"=== Page {i + 1} ===\n{p}" for i, p in enumerate(pages)
  ]


def extract_pdf(
    path: str, page_spec: str | None = None, want_tables: bool = False
) -> str:
  """Extracts text (and optional tables) from `path` using best available backend."""
  if not os.path.isfile(path):
    raise FileNotFoundError(f"PDF not found: {path}")
  errors: list[str] = []
  # Prefer pdfplumber first when tables are requested because its layout tables
  # are generally cleaner on engineering schedules.
  backends = (
      ("pdfplumber", _extract_pdfplumber),
      ("pymupdf", _extract_pymupdf),
      ("pypdf", _extract_pypdf),
  ) if want_tables else (
      ("pymupdf", _extract_pymupdf),
      ("pdfplumber", _extract_pdfplumber),
      ("pypdf", _extract_pypdf),
  )
  for name, fn in backends:
    try:
      total, chunks = fn(path, page_spec, want_tables)
      meta = (
          f"PDF: {path} | backend={name} | total_pages={total} |"
          f" extracted_pages={len(chunks)}"
      )
      return meta + "\n\n" + "\n\n".join(chunks)
    except ImportError:
      continue
    except Exception as exc:
      errors.append(f"{name}: {exc}")
  try:
    total, chunks = _extract_pdftotext(path, page_spec)
    meta = f"PDF: {path} | backend=pdftotext | extracted_pages={total}"
    return meta + "\n\n" + "\n\n".join(chunks)
  except Exception as exc:
    errors.append(f"pdftotext: {exc}")
  raise RuntimeError(
      f"Failed to extract {path}: " + ("; ".join(errors) or "no backend")
  )


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(
      description="Extract embedded text and tables from a PDF by page range."
  )
  parser.add_argument("path", help="Path to PDF file")
  parser.add_argument(
      "--pages", default=None, help="1-indexed page selection, e.g. 1-5,8"
  )
  parser.add_argument(
      "--tables", action="store_true", help="Also extract detected tables"
  )
  parser.add_argument(
      "--max-chars",
      type=int,
      default=0,
      help="Optional character limit for stdout (0 = unlimited)",
  )
  parser.add_argument(
      "--out", default=None, help="Optional output file path instead of stdout"
  )
  args = parser.parse_args(argv)
  try:
    output = extract_pdf(args.path, args.pages, args.tables)
  except Exception as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 1
  if args.out:
    parent = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(parent, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
      fh.write(output)
    print(f"Wrote {len(output)} chars to {args.out}")
    return 0
  if args.max_chars > 0 and len(output) > args.max_chars:
    output = (
        output[: args.max_chars]
        + f"\n[... truncated at {args.max_chars} chars; use --pages or --out ...]"
    )
  print(output)
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
