#!/usr/bin/env python3
"""Excel (.xlsx / .xlsm) formula and error auditor CLI.

Inspects sheets, counts live Excel formulas vs static values, flags spreadsheet
errors (`#REF!`, `#VALUE!`, `#NAME?`, `#DIV/0!`, `#N/A`, `#NUM!`, `#NULL!`,
`NaN`), warns when a workbook contains zero formulas, and reports empty cells
inside populated data regions. Uses `openpyxl` when installed and falls back to
pure-stdlib `zipfile` + `xml.etree.ElementTree` otherwise.

Usage:
  python3 xlsx_audit.py <workbook.xlsx> [--json] [--check-empty]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import posixpath
import sys
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

ERROR_TOKENS = (
    "#REF!",
    "#VALUE!",
    "#NAME?",
    "#DIV/0!",
    "#N/A",
    "#NUM!",
    "#NULL!",
)
MAX_SAMPLE_ITEMS = 25


def _is_error_str(value: Any) -> bool:
  if not isinstance(value, str):
    return False
  stripped = value.strip()
  if stripped in ERROR_TOKENS:
    return True
  return stripped.lower() in ("nan", "#err!", "inf", "-inf")


def _audit_openpyxl(path: str, check_empty: bool) -> dict[str, Any]:
  import openpyxl  # type: ignore[import-not-found]

  wb_f = openpyxl.load_workbook(path, data_only=False, read_only=True)
  wb_v = openpyxl.load_workbook(path, data_only=True, read_only=True)
  sheets: list[dict[str, Any]] = []
  total_formulas = 0
  total_errors = 0
  try:
    for name in wb_f.sheetnames:
      ws_f = wb_f[name]
      ws_v = wb_v[name]
      formula_count = 0
      numeric_static = 0
      non_empty = 0
      max_row = 0
      max_col = 0
      missing_cache = 0
      errors: list[dict[str, str]] = []
      empty_in_band = 0
      header_cells: list[str] = []

      rows_f = ws_f.iter_rows()
      rows_v = ws_v.iter_rows()
      for r_idx, (rf, rv) in enumerate(zip(rows_f, rows_v), 1):
        row_has_data = False
        row_empty = 0
        for c_idx, (cf, cv) in enumerate(zip(rf, rv), 1):
          fv = cf.value
          vv = cv.value
          coord = f"{openpyxl.utils.get_column_letter(c_idx)}{r_idx}"
          if fv is not None:
            row_has_data = True
            non_empty += 1
            if r_idx > max_row:
              max_row = r_idx
            if c_idx > max_col:
              max_col = c_idx
            if r_idx == 1 and len(header_cells) < 20:
              header_cells.append(str(vv if vv is not None else fv)[:40])
            if isinstance(fv, str) and fv.startswith("="):
              formula_count += 1
              if "#REF!" in fv:
                errors.append(
                    {"cell": coord, "issue": f"formula contains #REF!: {fv[:80]}"}
                )
              if vv is None:
                missing_cache += 1
            elif isinstance(fv, (int, float)) and not isinstance(fv, bool):
              if isinstance(fv, float) and math.isnan(fv):
                errors.append({"cell": coord, "issue": "NaN numeric value"})
              else:
                numeric_static += 1
            if _is_error_str(fv):
              errors.append({"cell": coord, "issue": f"error token: {fv}"})
          else:
            row_empty += 1
          if _is_error_str(vv) and not _is_error_str(fv):
            errors.append(
                {"cell": coord, "issue": f"cached value error: {vv}"}
            )
          elif isinstance(vv, float) and math.isnan(vv):
            errors.append({"cell": coord, "issue": "cached value is NaN"})
        if check_empty and row_has_data:
          empty_in_band += row_empty

      total_formulas += formula_count
      total_errors += len(errors)
      sheets.append({
          "name": name,
          "rows": max_row,
          "cols": max_col,
          "non_empty_cells": non_empty,
          "formula_cells": formula_count,
          "static_numeric_cells": numeric_static,
          "formulas_missing_cached_value": missing_cache,
          "empty_cells_in_data_rows": empty_in_band if check_empty else None,
          "header_preview": header_cells,
          "error_count": len(errors),
          "errors": errors[:MAX_SAMPLE_ITEMS],
      })
  finally:
    wb_f.close()
    wb_v.close()

  warnings: list[str] = []
  if total_formulas == 0:
    warnings.append(
        "ZERO Excel formulas found across all sheets (calculated values appear"
        " hardcoded)."
    )
  missing_total = sum(s["formulas_missing_cached_value"] for s in sheets)
  if missing_total > 0:
    warnings.append(
        f"{missing_total} formula cell(s) have no cached evaluated value"
        " (recalculate with LibreOffice headless if a reader uses"
        " data_only=True)."
    )
  return {
      "path": path,
      "backend": "openpyxl",
      "sheet_count": len(sheets),
      "total_formulas": total_formulas,
      "total_errors": total_errors,
      "warnings": warnings,
      "sheets": sheets,
  }


def _strip_ns(tag: str) -> str:
  return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _audit_stdlib(path: str, check_empty: bool) -> dict[str, Any]:
  sheets: list[dict[str, Any]] = []
  total_formulas = 0
  total_errors = 0
  with zipfile.ZipFile(path, "r") as zf:
    names = set(zf.namelist())
    shared_strings: list[str] = []
    if "xl/sharedStrings.xml" in names:
      ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
      for si in ss_root:
        if _strip_ns(si.tag) == "si":
          text = "".join(el.text or "" for el in si.iter() if _strip_ns(el.tag) == "t")
          shared_strings.append(text)

    sheet_entries: list[tuple[str, str]] = []
    if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
      rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
      rid_to_target: dict[str, str] = {}
      for rel in rels_root:
        rid = rel.attrib.get("Id", "")
        target = rel.attrib.get("Target", "")
        if rid and target:
          norm = (
              target.lstrip("/")
              if target.startswith("/")
              else posixpath.normpath(posixpath.join("xl", target))
          )
          rid_to_target[rid] = norm
      wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
      for el in wb_root.iter():
        if _strip_ns(el.tag) == "sheet":
          sname = el.attrib.get("name", "Sheet")
          rid = ""
          for ak, av in el.attrib.items():
            if ak.endswith("}id") or ak == "id":
              rid = av
              break
          target = rid_to_target.get(rid, "")
          if target in names:
            sheet_entries.append((sname, target))
    if not sheet_entries:
      for entry in sorted(names):
        if entry.startswith("xl/worksheets/sheet") and entry.endswith(".xml"):
          sheet_entries.append((posixpath.basename(entry), entry))

    for sname, entry in sheet_entries:
      root = ET.fromstring(zf.read(entry))
      formula_count = 0
      numeric_static = 0
      non_empty = 0
      missing_cache = 0
      max_row = 0
      errors: list[dict[str, str]] = []
      header_cells: list[str] = []
      for c in root.iter():
        if _strip_ns(c.tag) != "c":
          continue
        ref = c.attrib.get("r", "")
        ctype = c.attrib.get("t", "")
        f_text: str | None = None
        v_text: str | None = None
        for child in c:
          ctag = _strip_ns(child.tag)
          if ctag == "f":
            f_text = child.text or ""
          elif ctag == "v":
            v_text = child.text
        if f_text is None and v_text is None:
          continue
        non_empty += 1
        row_digits = "".join(ch for ch in ref if ch.isdigit())
        row_num = int(row_digits) if row_digits else 0
        if row_num > max_row:
          max_row = row_num
        display = v_text
        if ctype == "s" and v_text is not None and v_text.isdigit():
          idx = int(v_text)
          if 0 <= idx < len(shared_strings):
            display = shared_strings[idx]
        if row_num == 1 and len(header_cells) < 20 and display is not None:
          header_cells.append(str(display)[:40])
        if f_text is not None:
          formula_count += 1
          if "#REF!" in f_text:
            errors.append(
                {"cell": ref, "issue": f"formula contains #REF!: ={f_text[:80]}"}
            )
          if v_text is None:
            missing_cache += 1
        elif ctype in ("", "n") and v_text is not None:
          try:
            num = float(v_text)
            if math.isnan(num):
              errors.append({"cell": ref, "issue": "NaN numeric value"})
            else:
              numeric_static += 1
          except ValueError:
            pass
        if ctype == "e" or _is_error_str(display):
          errors.append({"cell": ref, "issue": f"error value: {display}"})

      total_formulas += formula_count
      total_errors += len(errors)
      sheets.append({
          "name": sname,
          "rows": max_row,
          "cols": None,
          "non_empty_cells": non_empty,
          "formula_cells": formula_count,
          "static_numeric_cells": numeric_static,
          "formulas_missing_cached_value": missing_cache,
          "empty_cells_in_data_rows": None if not check_empty else 0,
          "header_preview": header_cells,
          "error_count": len(errors),
          "errors": errors[:MAX_SAMPLE_ITEMS],
      })

  warnings: list[str] = []
  if total_formulas == 0:
    warnings.append(
        "ZERO Excel formulas found across all sheets (calculated values appear"
        " hardcoded)."
    )
  missing_total = sum(s["formulas_missing_cached_value"] for s in sheets)
  if missing_total > 0:
    warnings.append(
        f"{missing_total} formula cell(s) have no cached evaluated value."
    )
  return {
      "path": path,
      "backend": "stdlib-zipxml",
      "sheet_count": len(sheets),
      "total_formulas": total_formulas,
      "total_errors": total_errors,
      "warnings": warnings,
      "sheets": sheets,
  }


def audit_xlsx(path: str, check_empty: bool = False) -> dict[str, Any]:
  """Audits an `.xlsx`/`.xlsm` workbook and returns a structured report."""
  if not os.path.isfile(path):
    raise FileNotFoundError(f"Workbook not found: {path}")
  if not zipfile.is_zipfile(path):
    raise ValueError(f"Not a valid .xlsx zip archive: {path}")
  try:
    return _audit_openpyxl(path, check_empty)
  except ImportError:
    return _audit_stdlib(path, check_empty)


def format_report(report: dict[str, Any]) -> str:
  lines = [
      f"XLSX Audit: {report['path']} (backend={report['backend']},"
      f" sheets={report['sheet_count']},"
      f" total_formulas={report['total_formulas']},"
      f" total_errors={report['total_errors']})"
  ]
  for w in report.get("warnings") or []:
    lines.append(f"  [WARN] {w}")
  for s in report.get("sheets") or []:
    cols = "?" if s["cols"] is None else str(s["cols"])
    lines.append(
        f"  - Sheet '{s['name']}': rows={s['rows']}, cols={cols},"
        f" non_empty={s['non_empty_cells']},"
        f" formulas={s['formula_cells']},"
        f" static_nums={s['static_numeric_cells']},"
        f" missing_cache={s['formulas_missing_cached_value']},"
        f" errors={s['error_count']}"
    )
    if s.get("empty_cells_in_data_rows"):
      lines.append(
          f"      empty_cells_in_data_rows={s['empty_cells_in_data_rows']}"
      )
    for err in s.get("errors") or []:
      lines.append(f"      [ERROR] {err['cell']}: {err['issue']}")
  return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(
      description="Audit Excel workbook formulas, errors, and empty cells."
  )
  parser.add_argument("path", help="Path to .xlsx / .xlsm workbook")
  parser.add_argument(
      "--json", action="store_true", help="Print structured JSON report"
  )
  parser.add_argument(
      "--check-empty",
      action="store_true",
      help="Count empty cells inside populated data rows",
  )
  args = parser.parse_args(argv)
  try:
    report = audit_xlsx(args.path, check_empty=args.check_empty)
  except Exception as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 1
  if args.json:
    print(json.dumps(report, indent=2))
  else:
    print(format_report(report))
  return 2 if report["total_errors"] > 0 else 0


if __name__ == "__main__":
  raise SystemExit(main())
