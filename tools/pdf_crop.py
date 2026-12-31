#!/usr/bin/env python3
"""High-DPI PDF page/region renderer for inspecting drawings and small tables.

Tries `pymupdf` (fitz) first, falling back to `pdftoppm` CLI if installed.

Usage:
  python3 pdf_crop.py <file.pdf> --page 3 [--bbox x0,y0,x1,y1] [--norm]
      [--dpi 300] --out <crop.png>
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys


def parse_bbox(spec: str | None) -> tuple[float, float, float, float] | None:
  if not spec or not spec.strip():
    return None
  parts = [float(x.strip()) for x in spec.split(",")]
  if len(parts) != 4:
    raise ValueError("--bbox must have 4 comma-separated floats: x0,y0,x1,y1")
  x0, y0, x1, y1 = parts
  if x1 <= x0 or y1 <= y0:
    raise ValueError("--bbox requires x1 > x0 and y1 > y0")
  return x0, y0, x1, y1


def _render_pymupdf(
    path: str,
    page_num: int,
    bbox: tuple[float, float, float, float] | None,
    normalized: bool,
    dpi: int,
    out_path: str,
) -> tuple[int, int]:
  try:
    import pymupdf as fitz  # type: ignore[import-not-found]
  except ImportError:
    import fitz  # type: ignore[import-not-found]

  doc = fitz.open(path)
  try:
    if not (1 <= page_num <= len(doc)):
      raise ValueError(f"Page {page_num} out of range (1..{len(doc)})")
    page = doc[page_num - 1]
    clip = None
    if bbox is not None:
      x0, y0, x1, y1 = bbox
      rect = page.rect
      if normalized or all(0.0 <= v <= 1.0 for v in bbox):
        clip = fitz.Rect(
            rect.x0 + x0 * rect.width,
            rect.y0 + y0 * rect.height,
            rect.x0 + x1 * rect.width,
            rect.y0 + y1 * rect.height,
        )
      else:
        clip = fitz.Rect(x0, y0, x1, y1) & rect
    pix = page.get_pixmap(dpi=dpi, clip=clip, alpha=False)
    parent = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(parent, exist_ok=True)
    pix.save(out_path)
    return pix.width, pix.height
  finally:
    doc.close()


def _render_pdftoppm(
    path: str,
    page_num: int,
    bbox: tuple[float, float, float, float] | None,
    normalized: bool,
    dpi: int,
    out_path: str,
) -> tuple[int, int]:
  exe = shutil.which("pdftoppm")
  if not exe:
    raise RuntimeError("Neither pymupdf nor pdftoppm is available")
  parent = os.path.dirname(os.path.abspath(out_path))
  os.makedirs(parent, exist_ok=True)
  prefix = os.path.splitext(out_path)[0]
  cmd = [
      exe,
      "-png",
      "-r",
      str(dpi),
      "-f",
      str(page_num),
      "-l",
      str(page_num),
      "-singlefile",
  ]
  if bbox is not None and not normalized:
    x0, y0, x1, y1 = bbox
    scale = dpi / 72.0
    cmd += [
        "-x",
        str(int(round(x0 * scale))),
        "-y",
        str(int(round(y0 * scale))),
        "-W",
        str(max(1, int(round((x1 - x0) * scale)))),
        "-H",
        str(max(1, int(round((y1 - y0) * scale)))),
    ]
  cmd += [path, prefix]
  proc = subprocess.run(
      cmd, capture_output=True, text=True, check=False, timeout=120
  )
  if proc.returncode != 0:
    raise RuntimeError(f"pdftoppm failed ({proc.returncode}): {proc.stderr}")
  generated = prefix + ".png"
  if os.path.abspath(generated) != os.path.abspath(out_path):
    os.replace(generated, out_path)
  return 0, 0


def crop_pdf(
    path: str,
    page_num: int,
    out_path: str,
    bbox: tuple[float, float, float, float] | None = None,
    normalized: bool = False,
    dpi: int = 300,
) -> str:
  if not os.path.isfile(path):
    raise FileNotFoundError(f"PDF not found: {path}")
  dpi = max(72, min(600, int(dpi)))
  try:
    w, h = _render_pymupdf(path, page_num, bbox, normalized, dpi, out_path)
    return (
        f"Rendered page {page_num} of {path} to {out_path}"
        f" ({w}x{h} px @ {dpi} DPI, backend=pymupdf)"
    )
  except ImportError:
    _render_pdftoppm(path, page_num, bbox, normalized, dpi, out_path)
    return (
        f"Rendered page {page_num} of {path} to {out_path}"
        f" (@ {dpi} DPI, backend=pdftoppm)"
    )


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(
      description="Render a PDF page or region crop to a high-DPI PNG."
  )
  parser.add_argument("path", help="Path to PDF file")
  parser.add_argument(
      "--page", type=int, required=True, help="1-indexed page number"
  )
  parser.add_argument(
      "--bbox",
      default=None,
      help="Crop box x0,y0,x1,y1 (PDF points, or 0..1 fractions)",
  )
  parser.add_argument(
      "--norm",
      action="store_true",
      help="Treat --bbox values strictly as 0..1 normalized coordinates",
  )
  parser.add_argument(
      "--dpi", type=int, default=300, help="Output DPI (72..600, default 300)"
  )
  parser.add_argument("--out", required=True, help="Output PNG path")
  args = parser.parse_args(argv)
  try:
    bbox = parse_bbox(args.bbox)
    msg = crop_pdf(args.path, args.page, args.out, bbox, args.norm, args.dpi)
  except Exception as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 1
  print(msg)
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
