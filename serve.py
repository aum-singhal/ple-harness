# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tool-calling harness for any OpenAI-compatible model endpoint.

Connects to `MODEL_BASE_URL` using `MODEL_API_KEY` and `MODEL_NAME`. The model
works in the task container through four built-in tools (`bash`, `read_file`,
`write_file`, `edit_file`) plus the task's own MCP tools, and finishes when it
provides a complete answer without calling a tool. That answer becomes the final
message. Calls go to the Chat Completions API, or to the Responses API for
OpenAI's GPT-6 models (`RESPONSES_MODELS`).

Optional environment variables:
- Model/provider: `HARNESS_MODEL_PROFILE` (`auto` | `nim` | `gemini-hydrogen`),
  `MAX_OUTPUT_TOKENS` (or `MAX_TOKENS`, default `32768`), `COMPACT_AT_TOKENS`
  (default `150000`), `REASONING_EFFORT` (clamped to `{low, medium, high, xhigh}`
  for Gemini 4 models so `minimal` is never sent), `NIM_MAX_RPM` (default `10`
  for `nim`, `0` otherwise), `NIM_ENABLE_THINKING` (default `1`),
  `NIM_FORCE_NONEMPTY_CONTENT` (default `1`), `NIM_SEND_REASONING_EFFORT`
  (default `0`), `STREAM_RESPONSES` (default `1`).
- Modular `v1` flags (all default `"1"`, set `"0"` for ablations):
  `ENABLE_INVENTORY`, `ENABLE_DOC_TOOLS`, `ENABLE_MCP_FILTER`,
  `ENABLE_VERIFY_GATE`, `MAX_REPAIR_ROUNDS` (default `2`),
  `MCP_FILTER_THRESHOLD` (default `40`), `TOOL_RESULT_CHARS` (default `15000`).
"""

from __future__ import annotations

import ast
import asyncio
import datetime
import email.utils
import json
import os
import posixpath
import random
import re
import shlex
import sys
import time
import types
from typing import Any

import openai
import taskbridge


def _env_bool(name: str, default: bool) -> bool:
  raw = os.environ.get(name)
  if raw is None or raw.strip() == "":
    return default
  return raw.strip().lower() not in ("0", "false", "no", "off")


def _env_int(name: str, default: int, minimum: int = 0) -> int:
  raw = os.environ.get(name)
  if raw is None or raw.strip() == "":
    return default
  try:
    return max(minimum, int(raw.strip()))
  except ValueError:
    return default


def detect_profile(
    model: str, base_url: str | None, raw_profile: str | None = None
) -> str:
  """Selects provider profile (`nim`, `gemini-hydrogen`, or `default`)."""
  override = (raw_profile or "auto").strip().lower()
  if override in ("nim", "gemini-hydrogen"):
    return override
  low_url = (base_url or "").lower()
  low_model = (model or "").lower()
  if "integrate.api.nvidia.com" in low_url or "nemotron" in low_model:
    return "nim"
  if "gemini-4-hydrogen" in low_model:
    return "gemini-hydrogen"
  return "default"


MODEL = os.environ.get("MODEL_NAME", "")
BASE_URL = (
    os.environ.get("MODEL_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or ""
)
API_KEY = (
    os.environ.get("MODEL_API_KEY")
    or os.environ.get("OPENAI_API_KEY")
    or "none"
)
PROFILE = detect_profile(
    MODEL, BASE_URL, os.environ.get("HARNESS_MODEL_PROFILE")
)

# The model's highest reasoning level: max for Claude, GLM, GPT-6 and
# DeepSeek-V4, high for the others (Gemini refuses max). REASONING_EFFORT
# overrides it.
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
GEMINI_4_EFFORTS = ("low", "medium", "high", "xhigh")


def resolve_effort(model: str, raw: str | None) -> str:
  """Resolves `reasoning_effort`, clamping Gemini 4 models to valid levels."""
  low = model.lower()
  value = (raw or "").strip().lower()
  if "gemini-4" in low or "hydrogen" in low:
    if value in GEMINI_4_EFFORTS:
      return value
    if value == "max":
      return "xhigh"
    # Never send `minimal` or `none` (HTTP 400 on Gemini 4 Hydrogen/Carbon/Neon).
    return "high"
  if value:
    return value
  return "max" if any(m in low for m in MAX_EFFORT_MODELS) else "high"


def build_effort(profile: str, model: str, raw: str | None) -> dict[str, str]:
  """Returns the `reasoning_effort` request kwarg dict for `profile`."""
  if profile == "nim":
    if _env_bool("NIM_SEND_REASONING_EFFORT", False) and (raw or "").strip():
      return {"reasoning_effort": raw.strip().lower()}
    return {}
  return {"reasoning_effort": resolve_effort(model, raw)}


def build_extra_body(profile: str) -> dict[str, Any]:
  """Returns provider-specific `extra_body` kwargs for `profile`."""
  if profile != "nim":
    return {}
  kwargs: dict[str, Any] = {}
  if _env_bool("NIM_ENABLE_THINKING", True):
    kwargs["enable_thinking"] = True
  if _env_bool("NIM_FORCE_NONEMPTY_CONTENT", True):
    kwargs["force_nonempty_content"] = True
  return {"chat_template_kwargs": kwargs} if kwargs else {}


def resolve_rpm(profile: str, raw: str | None) -> float:
  """Resolves proactive RPM cap (safe default 10 for nim, 0 disabled else)."""
  if raw is not None and raw.strip() != "":
    try:
      return max(0.0, float(raw.strip()))
    except ValueError:
      pass
  # Default 10 RPM keeps 4 parallel matrix batches safely under NIM's ~40 RPM cap.
  return 10.0 if profile == "nim" else 0.0


def parse_retry_after(exc: Any) -> float | None:
  """Parses numeric or HTTP-date `Retry-After` header from an API exception."""
  response = getattr(exc, "response", None)
  headers = getattr(response, "headers", None)
  if not headers:
    return None
  raw = headers.get("retry-after") or headers.get("Retry-After")
  if not raw:
    return None
  text = str(raw).strip()
  try:
    return max(0.0, float(text))
  except ValueError:
    pass
  try:
    dt = email.utils.parsedate_to_datetime(text)
    if dt.tzinfo is None:
      dt = dt.replace(tzinfo=datetime.timezone.utc)
    return max(
        0.0, (dt - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
    )
  except (TypeError, ValueError, OverflowError):
    return None


def backoff_delay(
    attempt: int,
    base: float = 2.0,
    cap: float = 60.0,
    retry_after: float | None = None,
) -> float:
  """Returns `Retry-After` if provided, else full-jitter exponential backoff."""
  if retry_after is not None:
    return retry_after
  ceiling = min(cap, base * (2 ** max(0, attempt)))
  return random.uniform(0.0, ceiling)


class RPMPacer:
  """Monotonic-clock request pacer with small jitter to prevent RPM bursts."""

  def __init__(
      self,
      max_rpm: float,
      clock=time.monotonic,
      sleeper=asyncio.sleep,
      jitter_fn=None,
  ):
    self.max_rpm = max(0.0, float(max_rpm))
    self._clock = clock
    self._sleep = sleeper
    self._jitter = jitter_fn or (lambda: random.uniform(0.05, 0.35))
    self._next_allowed = 0.0

  async def wait(self, time_left_fn=None, reserve: float = 0.0) -> float:
    """Sleeps as needed before the next request, returning seconds slept."""
    if self.max_rpm <= 0:
      return 0.0
    interval = 60.0 / self.max_rpm
    now = self._clock()
    delay = max(0.0, self._next_allowed - now)
    if delay > 0:
      if time_left_fn is not None:
        left = time_left_fn()
        if left is not None and left - delay < reserve:
          raise OutOfTime(f"not enough time left to wait {delay:.1f}s for RPM pacer")
      await self._sleep(delay)
    after = self._clock()
    self._next_allowed = after + interval + max(0.0, self._jitter())
    return delay


EFFORT = resolve_effort(MODEL, os.environ.get("REASONING_EFFORT"))
STREAM_RESPONSES = _env_bool("STREAM_RESPONSES", True)
MAX_429_ATTEMPTS = 15
MAX_TRANSIENT_ATTEMPTS = 5
BACKOFF_BASE_SEC = 2.0
BACKOFF_CAP_SEC = 60.0

# OpenAI's GPT-6 models only support function tools combined with
# reasoning_effort on the Responses API. Other models also switch to
# /v1/responses if /v1/chat/completions returns a 400 directing them there.
RESPONSES_MODELS = ("gpt-6",)
RESPONSES_ONLY = re.compile(
    r"/v1/responses|not supported.{0,80} in /v1/chat/completions"
)
# Claude reuses a cached prompt prefix only where a request marks one
# (marked()); other models cache on their own.
CACHE_MARK = PROFILE == "default" and "claude" in MODEL.lower()
COMPACT_AT_TOKENS = int(os.environ.get("COMPACT_AT_TOKENS", "150000"))
TOOL_RESULT_CHARS = _env_int("TOOL_RESULT_CHARS", 15_000, minimum=1000)
# Directory inside the serve bundle and task container for offline helper CLIs.
LOCAL_TOOLS_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "tools"
)
CONTAINER_TOOLS_DIR = "/tmp/ple_tools"
DOC_TOOL_FILES = ("pdf_extract.py", "pdf_crop.py", "xlsx_audit.py")
# MCP tools are offered as functions up to this many characters of JSON in all
DIRECT_MCP_CHARS = 40_000
# When ENABLE_MCP_FILTER=1, switch to lazy meta-tools above this tool count
DEFAULT_MCP_FILTER_THRESHOLD = 40
# functions one request may offer (OpenAI's limit), the built-in four included
MAX_TOOLS = 128
KEEP_RECENT_RESULTS = 12
FINISH_MARGIN_SEC = 180
RETRY_WAITS = (5, 15, 30, 60, 120)
# How endpoints word an error saying the conversation no longer fits (xAI's:
# "maximum prompt length is N but the request contains M tokens"). OpenAI's
# error for too many tools ("'tools': array too long") does not match.
CONTEXT_FULL = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many"
    r" tokens|prompt is too long|maximum prompt length"
    r"|(input|prompt|request|messages?)\b[^.]{0,40}(too long|exceed)"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
# The context window and the prompt's share of it, as vLLM, OpenAI, Anthropic,
# Gemini and xAI word them in such an error.
WINDOW_RE = re.compile(
    r"maximum context length (?:is |of )?(\d+)"
    r"|context (?:window|length|size)(?: limit)?(?: is| of)? (\d+)"
    r"|tokens? > (\d+) maximum|maximum number of tokens allowed \((\d+)\)"
    r"|maximum prompt length is (\d+)",
    re.I,
)
PROMPT_RE = re.compile(
    r"(\d+) input tokens|(\d+) in the messages|prompt is too long: (\d+)"
    r"|input token count \((\d+)\)|request contains (\d+) tokens",
    re.I,
)
MIN_OUTPUT = 1024  # the fewest output tokens to ask for
# characters an unread tool result keeps, however full the context
UNREAD_KEEP = 600
# tokens left free in the window, since tokenizers count a little differently
CONTEXT_MARGIN = 1024
# How endpoints word an error refusing a parameter or value outright, unlike one
# that names a smaller maximum.
UNSUPPORTED = re.compile(
    r"unsupported|unrecogni[sz]ed|unknown|not supported|does not support|not"
    r" (allowed|permitted)"
    r"|extra (inputs|fields)|unexpected",
    re.I,
)
# The standard fields of a streamed tool call, of its function, and of a reply's
# delta. Any other field an endpoint sends goes back with the message: Gemini
# refuses a tool call without its thought signature, which comes in the call's
# extra_content.
CALL_FIELDS = {"index", "id", "type", "function"}
FUNCTION_FIELDS = {"name", "arguments"}
DELTA_FIELDS = {
    "role",
    "content",
    "tool_calls",
    "function_call",
    "refusal",
    "audio",
    "annotations",
    "reasoning_content",
    "reasoning",
}

client = openai.AsyncOpenAI(
    base_url=BASE_URL or None,
    api_key=API_KEY,
    max_retries=0,
    timeout=900,
)

SYSTEM = """You are an expert physical-engineering assistant working inside an offline Linux task container. Your built-in tools act inside the container: `bash`, `read_file`, `write_file`, and `edit_file`. The container has NO internet access: never run `pip install`, `apt-get`, `curl`, or `wget` to fetch packages or external docs.

## Working Discipline
1. **Read the entire task and workspace manifest first.** Before designing a solution, inspect the full task specification and the Phase 0 workspace manifest (file paths, sizes, PDF page counts, spreadsheet sheet names/headers, IFC/DXF/DWG counts, and `SUPERSEDED`/`archive`/`preliminary`/`draft` markers). Always verify which revision governs when multiple versions exist.
2. **Never call `read_file` on binary or huge CAD/BIM files.** For `.pdf`, `.docx`, `.xlsx`, `.xlsm`, `.pptx`, `.zip`, `.dwg`, images, `.ifc`, or `.dxf`, use Python scripts or the offline helper CLIs staged under `/tmp/ple_tools/`:
   - `python3 /tmp/ple_tools/pdf_extract.py <file.pdf> [--pages 1-5,8] [--tables] [--out <txt>]` — extract exact embedded text and tables by page range. Always prefer text/table extraction before assuming a page is unreadable.
   - `python3 /tmp/ple_tools/pdf_crop.py <file.pdf> --page N [--bbox x0,y0,x1,y1] [--dpi 300] --out <crop.png>` — render a high-DPI PNG crop of a drawing detail or small-font schedule.
   - `python3 /tmp/ple_tools/xlsx_audit.py <workbook.xlsx> [--json] [--check-empty]` — audit sheets, live formulas vs static values, cached values, and formula errors (`#REF!`, `#VALUE!`, `#NAME?`, `#DIV/0!`, `#N/A`, `#NUM!`, `NaN`).
3. **Script-first execution.** Write modular `.py` files with `write_file` (which syntax-checks them via `ast.parse`) and run them via `bash`. Avoid giant multi-page `python3 - <<'EOF'` heredocs — they are brittle and waste turns on syntax/quoting mistakes. If a tool output is spilled to `/tmp/ple_spill_*.txt`, inspect only the relevant slice with `head`, `tail`, `rg`, or Python.
4. **Live engineering math and units.** Compute every number in code rather than mentally. Track units explicitly (imperial vs SI: ft/in/mm/m, psf/kPa/MPa, kip/kN, ksi/psi, kW/MW/kVA, dB/dBA, GPM/Lps, CFM/m3s, BTU/hr, USD) and check every hard threshold, setback, safety factor, load combination, code clause, and spec priority stated in the prompt and governing documents.
5. **Real deliverables with live spreadsheet formulas.**
   - Write each requested deliverable exactly where, under the name, and in the format the prompt specifies.
   - Produce office/CAD/BIM deliverables (`.xlsx`, `.docx`, `.pdf`, `.pptx`, `.ifc`, `.dxf`) with Python libraries available in the container so they are valid files.
   - In Excel workbooks (`.xlsx`/`.xlsm`), use **live Excel formulas (`=...`)** for derived/calculated cells instead of hardcoding computed values. When LibreOffice (`soffice`) is available, recalculate formulas (`soffice --headless --convert-to xlsx`) so cached values are populated cleanly, then run `xlsx_audit.py` to confirm zero formula errors and non-zero live formulas.
   - In `.ifc` deliverables, validate header/trailer (`ISO-10303-21;` ... `END-ISO-10303-21;`), schema version, required entities, and spatial/numeric constraints.
   - In `.json`/`.csv`/`.md`/`.txt` deliverables, verify strict syntax, column headers, units, dates, and zero leftover `TBD`/`TODO`/`INSERT HERE` placeholders.
6. **Verify honestly against every requirement before finishing.** Never declare success based on intuition or assumptions. Re-open every output file, run deterministic checks against the prompt's constraints (including any tests or hard gates mentioned in the task), check that the final `bash` check exited `0`, and fix real defects before responding. Note any remaining limitation candidly rather than claiming unverified passes.
7. **Final answer format.** When all work is verified, answer without calling a tool: give a concise summary naming the exact path of every deliverable file, the key quantitative results (with units), and the verification checks performed.{mcp}"""

MCP_DIRECT = """

## Task MCP Tools
This task exposes its own MCP tools directly as functions named `<server>__<tool>`."""

MCP_CATALOG = """

## Task MCP Tools
This task exposes its own MCP tools, listed below by server. Call `mcp_find` to inspect a tool's parameters, then `mcp_call` to invoke it.
{catalog}"""

MCP_FILTERED_CATALOG = """

## Task MCP Tools (Lazy Discovery)
This task exposes a large set of MCP tools across the servers listed below. Use `mcp_search` (paginated search by keyword and/or server name) to find relevant tool names, `mcp_describe` to fetch the exact JSON parameter schema for specific tool name(s), and `mcp_call` to invoke a tool.
{catalog}"""

SUMMARY_PROMPT = """The conversation is getting long, so the earlier turns will be removed. Write notes that let you \
continue without them: what the task requires, what you found in the files (including governing vs superseded revisions), \
every file you created or changed (with its path and verification state), the exact numbers, units, and decisions so far, \
and what remains to do. Be specific."""


def tool(
    name: str, description: str, required: list[str], **properties: Any
) -> dict[str, Any]:
  """Builds an OpenAI function-tool definition dictionary.

  Args:
    name: Tool function name.
    description: Human-readable tool description.
    required: List of required parameter names.
    **properties: Parameter JSON Schema definitions keyed by parameter name.

  Returns:
    An OpenAI function-tool specification dictionary.
  """
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": properties,
              "required": required,
          },
      },
  }


TOOLS = [
    tool(
        "bash",
        "Run a bash command in the task container and return its exit code and"
        " output. Each call starts a new shell in the working directory: only"
        " files persist between calls.",
        ["command"],
        command={"type": "string"},
        timeout_sec={
            "type": "integer",
            "description": (
                "Stop the command after this many seconds (default 120)."
            ),
        },
    ),
    tool(
        "read_file",
        "Read a text file from the task container.",
        ["path"],
        path={"type": "string"},
    ),
    tool(
        "write_file",
        "Create or overwrite a file in the task container; parent directories"
        " are created.",
        ["path", "content"],
        path={"type": "string"},
        content={"type": "string"},
        append={
            "type": "boolean",
            "description": (
                "Add to the end of the file instead (write a large file in"
                " parts)."
            ),
        },
    ),
    tool(
        "edit_file",
        "Replace exact text in a file. old_text must occur exactly once unless"
        " replace_all is true.",
        ["path", "old_text", "new_text"],
        path={"type": "string"},
        old_text={"type": "string"},
        new_text={"type": "string"},
        replace_all={"type": "boolean"},
    ),
]
MCP_TOOLS = [
    tool(
        "mcp_find",
        "Show the description and parameters of the task's own tools that match"
        " a query.",
        ["query"],
        query={
            "type": "string",
            "description": "A tool name, or words describing what you need.",
        },
    ),
    tool(
        "mcp_call",
        "Run one of the task's own tools.",
        ["tool", "arguments"],
        tool={"type": "string", "description": "The tool's name as listed."},
        arguments={"type": "object"},
    ),
]
MCP_FILTERED_TOOLS = [
    tool(
        "mcp_search",
        "Search or browse the task's MCP tools with pagination. Returns compact"
        " tool names and short descriptions; call mcp_describe next for full"
        " parameter schemas.",
        [],
        query={
            "type": "string",
            "description": (
                "Optional tool name or keyword query. Leave empty to list"
                " tools."
            ),
        },
        server={
            "type": "string",
            "description": "Optional MCP server name filter.",
        },
        offset={
            "type": "integer",
            "description": "0-based pagination offset (default 0).",
        },
        limit={
            "type": "integer",
            "description": "Maximum results to return (default 15, max 40).",
        },
    ),
    tool(
        "mcp_describe",
        "Return full descriptions and JSON parameter schemas for one or more"
        " MCP tool names.",
        ["names"],
        names={
            "type": "array",
            "items": {"type": "string"},
            "description": "Exact MCP tool name(s) returned by mcp_search.",
        },
    ),
    tool(
        "mcp_call",
        "Run one of the task's own MCP tools.",
        ["tool", "arguments"],
        tool={"type": "string", "description": "The tool's name as listed."},
        arguments={"type": "object"},
    ),
]

BINARY_EXTENSIONS = frozenset({
    ".pdf",
    ".docx",
    ".doc",
    ".xlsx",
    ".xlsm",
    ".xls",
    ".pptx",
    ".ppt",
    ".dwg",
    ".zip",
    ".tar",
    ".gz",
    ".7z",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".tif",
    ".tiff",
    ".bmp",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".bin",
    ".parquet",
    ".feather",
    ".pkl",
    ".pickle",
    ".pyc",
    ".so",
    ".whl",
})
CAD_TEXT_EXTENSIONS = frozenset({".ifc", ".dxf"})
HEREDOC_MARKERS = frozenset({"EOF", "END", "PY", "PYTHON", "HEREDOC", "SCRIPT"})

# Phase 0 workspace manifest script run inside the offline task container.
# Pure stdlib with opportunistic parser imports so it never fails or hangs.
INVENTORY_SCRIPT = r"""
import csv, hashlib, importlib.util, os, posixpath, re, shutil, sys, zipfile
import xml.etree.ElementTree as ET

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.getcwd())
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".cache", ".pytest_cache"}
FLAG_RE = re.compile(r"(supersed|archive|obsolete|preliminar|draft|backup|old[_-]|rev[_\s-]*0\b)", re.I)
MAX_FILES = 400
MAX_HASH_BYTES = 50 * 1024 * 1024

def sha12(path, size):
    if size > MAX_HASH_BYTES:
        return "skip>50MB"
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()[:12]
    except Exception:
        return "err"

def pdf_pages(path):
    try:
        import pymupdf
        d = pymupdf.open(path)
        n = len(d)
        d.close()
        return n
    except Exception:
        pass
    try:
        from pypdf import PdfReader
        return len(PdfReader(path).pages)
    except Exception:
        pass
    try:
        with open(path, "rb") as f:
            data = f.read(8 * 1024 * 1024)
        return len(re.findall(rb"/Type\s*/Page\b", data))
    except Exception:
        return None

def xlsx_info(path):
    try:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        parts = []
        for s in wb.sheetnames[:12]:
            ws = wb[s]
            hdr = []
            for row in ws.iter_rows(max_row=2, values_only=True):
                vals = [str(v)[:28] for v in row if v is not None]
                if vals:
                    hdr = vals[:8]
                    break
            parts.append(f"{s}({','.join(hdr)})" if hdr else s)
        extra = f"+{len(wb.sheetnames)-12}" if len(wb.sheetnames) > 12 else ""
        wb.close()
        return "; ".join(parts) + extra
    except Exception:
        pass
    try:
        with zipfile.ZipFile(path) as zf:
            if "xl/workbook.xml" in zf.namelist():
                root = ET.fromstring(zf.read("xl/workbook.xml"))
                names = [el.attrib.get("name", "?") for el in root.iter() if el.tag.endswith("}sheet") or el.tag == "sheet"]
                return ", ".join(names[:12]) + (f"+{len(names)-12}" if len(names) > 12 else "")
    except Exception:
        return None
    return None

def csv_info(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            first = f.readline()
            rows = 1
            for _ in f:
                rows += 1
                if rows >= 200000:
                    break
        hdr = [c.strip()[:28] for c in next(csv.reader([first]))[:10]] if first else []
        return f"rows~{rows}, cols={hdr}"
    except Exception:
        return None

def line_count_quick(path):
    try:
        with open(path, "rb") as f:
            return sum(buf.count(b"\n") for buf in iter(lambda: f.read(1 << 20), b""))
    except Exception:
        return None

files = []
ext_counts = {}
flagged = []
for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
    for fn in sorted(filenames):
        full = os.path.join(dirpath, fn)
        rel = os.path.relpath(full, ROOT)
        if os.path.islink(full):
            continue
        try:
            st = os.stat(full)
        except OSError:
            continue
        ext = os.path.splitext(fn)[1].lower() or "(noext)"
        ext_counts[ext] = ext_counts.get(ext, 0) + 1
        if FLAG_RE.search(rel):
            flagged.append(rel)
        files.append((rel, st.st_size, ext, full))

print(f"## Phase 0 Deterministic Workspace Manifest (root={ROOT})")
print(f"Total files: {len(files)} | By type: " + ", ".join(f"{k}:{v}" for k, v in sorted(ext_counts.items(), key=lambda x: (-x[1], x[0]))[:18]))
cad_counts = {k: ext_counts[k] for k in (".ifc", ".dxf", ".dwg", ".rvt", ".step", ".stp") if k in ext_counts}
print("CAD/BIM presence: " + (", ".join(f"{k}={v}" for k, v in sorted(cad_counts.items())) if cad_counts else "none"))
if flagged:
    print("REVISION/ARCHIVE FLAGS (verify governing revision!):")
    for fp in flagged[:25]:
        print(f"  ! {fp}")
    if len(flagged) > 25:
        print(f"  ... +{len(flagged)-25} more flagged")

print("\nFiles (path | bytes | sha256[:12] | metadata):")
for rel, sz, ext, full in files[:MAX_FILES]:
    meta = []
    if ext == ".pdf":
        p = pdf_pages(full)
        if p is not None:
            meta.append(f"pages={p}")
    elif ext in (".xlsx", ".xlsm"):
        xi = xlsx_info(full)
        if xi:
            meta.append(f"sheets=[{xi}]")
    elif ext in (".csv", ".tsv"):
        ci = csv_info(full)
        if ci:
            meta.append(ci)
    elif ext in (".ifc", ".dxf"):
        lc = line_count_quick(full)
        if lc is not None:
            meta.append(f"CAD/BIM lines={lc}")
    elif ext == ".zip":
        try:
            with zipfile.ZipFile(full) as zf:
                meta.append(f"members={len(zf.namelist())}")
        except Exception:
            pass
    if FLAG_RE.search(rel):
        meta.append("FLAG:revision/archive")
    h = sha12(full, sz)
    extra = f" | {'; '.join(meta)}" if meta else ""
    print(f"- {rel} | {sz} B | {h}{extra}")
if len(files) > MAX_FILES:
    print(f"... ({len(files) - MAX_FILES} additional files omitted; inspect with find/ls)")

pkgs = ["numpy", "scipy", "pandas", "openpyxl", "pymupdf", "fitz", "pdfplumber", "pypdf", "docx", "pptx", "ifcopenshell", "ezdxf", "matplotlib", "PIL", "cv2", "pytesseract", "shapely", "geopandas", "trimesh", "sympy", "pint", "yaml", "lxml"]
avail_pkgs = [p for p in pkgs if importlib.util.find_spec(p) is not None]
clis = ["libreoffice", "soffice", "pdftotext", "pdftoppm", "tesseract", "gs", "pandoc", "unzip", "rg"]
avail_clis = [c for c in clis if shutil.which(c) is not None]
print("\nOffline Environment Probe (NO INTERNET — do NOT run pip install or apt-get):")
print("- Python:", sys.version.split()[0], "| Packages:", ", ".join(avail_pkgs) or "(stdlib only)")
print("- CLIs:", ", ".join(avail_clis) or "(none detected)")
"""


def extract_output_candidates(instruction: str) -> list[str]:
  """Extracts explicit deliverable file paths/names mentioned in `instruction`."""
  if not instruction:
    return []
  ext_pat = (
      r"(?:xlsx|xlsm|xls|pdf|docx|pptx|csv|tsv|json|md|txt|ifc|dxf|zip|html|png)"
  )
  candidates: list[str] = []
  seen: set[str] = set()
  # Absolute paths (e.g. /app/output/report.md)
  for m in re.finditer(rf"(?<![\w/.-])(/[A-Za-z0-9_./-]+\.{ext_pat})\b", instruction, re.I):
    p = m.group(1).rstrip(".,;:)'\"")
    if p not in seen and not p.startswith("/tmp/ple_"):
      seen.add(p)
      candidates.append(p)
  # Relative paths or filenames in backticks / explicit deliverable phrases
  for m in re.finditer(
      rf"`([A-Za-z0-9_./-]+\.{ext_pat})`", instruction, re.I
  ):
    p = m.group(1).strip()
    if p not in seen and not p.startswith(("http", "www.", "/")):
      seen.add(p)
      candidates.append(p)
  return candidates[:25]


def extract_prompt_units(instruction: str) -> list[str]:
  """Extracts distinct engineering unit tokens referenced in `instruction`."""
  if not instruction:
    return []
  unit_re = re.compile(
      r"\b(kW|MW|kVA|MVA|kV|psf|ksi|psi|kPa|MPa|kip|kips|kN|dBA|dB|GPM|CFM|BTU)\b"
  )
  seen: list[str] = []
  for m in unit_re.finditer(instruction):
    u = m.group(1)
    if u not in seen:
      seen.append(u)
  return seen[:12]


VERIFY_SCRIPT = r"""
import ast, csv, json, os, re, subprocess, sys, zipfile

payload = json.loads(sys.argv[1])
root = payload["root"]
candidates = payload.get("candidates", [])
units = payload.get("units", [])
tools_dir = payload.get("tools_dir", "/tmp/ple_tools")
xlsx_audit_py = os.path.join(tools_dir, "xlsx_audit.py")

issues = []
warnings = []
checked = []
seen = set()

def resolve(p):
    return p if os.path.isabs(p) else os.path.join(root, p)

for raw in candidates:
    full = resolve(raw)
    if full in seen:
        continue
    seen.add(full)
    # Only flag missing if it looks like an explicit path or deliverable filename;
    # keep input filenames that already exist harmlessly checked.
    if not os.path.exists(full):
        if raw.startswith("/") or "/" in raw:
            # Check under root/output or case-insensitive basename as fallback info
            issues.append(f"MISSING deliverable path referenced in prompt: {raw}")
        continue
    if os.path.isdir(full):
        continue
    size = os.path.getsize(full)
    ext = os.path.splitext(full)[1].lower()
    checked.append(f"{raw} ({size} B)")
    if size == 0:
        issues.append(f"EMPTY file (0 bytes): {raw}")
        continue
    if ext in (".xlsx", ".xlsm"):
        if os.path.isfile(xlsx_audit_py):
            proc = subprocess.run(
                [sys.executable, xlsx_audit_py, full, "--json"],
                capture_output=True, text=True, timeout=60, check=False,
            )
            if proc.returncode in (0, 2) and proc.stdout.strip():
                try:
                    rep = json.loads(proc.stdout)
                    if rep.get("total_errors", 0) > 0:
                        issues.append(
                            f"XLSX formula/value errors in {raw}: {rep['total_errors']} error(s)"
                        )
                    for w in rep.get("warnings") or []:
                        warnings.append(f"{raw}: {w}")
                except Exception as exc:
                    warnings.append(f"Could not parse xlsx_audit JSON for {raw}: {exc}")
            elif proc.returncode != 0:
                issues.append(f"XLSX audit failed for {raw}: {proc.stderr.strip()[:200]}")
        elif not zipfile.is_zipfile(full):
            issues.append(f"CORRUPT .xlsx (not a valid zip): {raw}")
    elif ext == ".json":
        try:
            with open(full, "r", encoding="utf-8") as f:
                json.load(f)
        except Exception as exc:
            issues.append(f"INVALID JSON in {raw}: {exc}")
    elif ext == ".csv":
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as f:
                rows = list(csv.reader(f))
            if len(rows) < 1 or not any(rows[0]):
                issues.append(f"INVALID/EMPTY CSV header in {raw}")
        except Exception as exc:
            issues.append(f"INVALID CSV in {raw}: {exc}")
    elif ext == ".py":
        try:
            with open(full, "r", encoding="utf-8") as f:
                ast.parse(f.read(), filename=raw)
        except SyntaxError as exc:
            issues.append(f"SYNTAX ERROR in {raw} line {exc.lineno}: {exc.msg}")
    elif ext == ".ifc":
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as f:
                head = f.read(256)
                f.seek(max(0, size - 256))
                tail = f.read(256)
            if "ISO-10303-21;" not in head:
                issues.append(f"INVALID IFC header in {raw} (missing ISO-10303-21;)")
            if "END-ISO-10303-21;" not in tail:
                issues.append(f"INVALID IFC trailer in {raw} (missing END-ISO-10303-21;)")
        except Exception as exc:
            issues.append(f"IFC read error for {raw}: {exc}")
    elif ext == ".zip":
        try:
            with zipfile.ZipFile(full, "r") as zf:
                names = zf.namelist()
                if not names:
                    issues.append(f"EMPTY zip archive: {raw}")
                bad = zf.testzip()
                if bad is not None:
                    issues.append(f"CORRUPT zip member {bad} in {raw}")
        except Exception as exc:
            issues.append(f"INVALID zip {raw}: {exc}")
    elif ext in (".md", ".txt"):
        try:
            with open(full, "r", encoding="utf-8") as f:
                text = f.read()
            if not text.strip():
                issues.append(f"WHITESPACE-ONLY text file: {raw}")
            elif re.search(r"\b(INSERT HERE|PLACEHOLDER|TBD)\b", text):
                warnings.append(f"{raw}: contains placeholder/TBD marker(s)")
        except UnicodeDecodeError as exc:
            issues.append(f"NON-UTF8 text in {raw}: {exc}")

if units and not checked:
    warnings.append(
        "Prompt references engineering units (" + ", ".join(units[:8])
        + ") but no referenced output file was verified in workspace."
    )

print(json.dumps({"checked": checked, "issues": issues, "warnings": warnings}))
"""


def format_binary_hint(path: str, data: bytes, doc_tools_enabled: bool) -> str | None:
  """Returns a compact metadata/parser hint for binary or large CAD/BIM files."""
  ext = posixpath.splitext(path)[1].lower()
  size = len(data)
  magic = data[:8]
  is_null_bin = b"\0" in data[:8192]
  if ext in CAD_TEXT_EXTENSIONS and not is_null_bin:
    if size <= TOOL_RESULT_CHARS:
      return None
    lines = data.decode("utf-8", "replace").splitlines()
    head = "\n".join(lines[:12])
    tail = "\n".join(lines[-4:])
    return (
        f"{path} is a large CAD/BIM text file ({ext}, {size} bytes,"
        f" {len(lines)} lines). Use Python (`ifcopenshell`/`ezdxf`/regex) to"
        f" inspect it instead of loading raw text.\n--- head ---\n{head}\n"
        f"--- tail ---\n{tail}"
    )
  if ext not in BINARY_EXTENSIONS and not is_null_bin:
    return None
  label = ext or "binary"
  if magic.startswith(b"%PDF"):
    hint = (
        f"python3 {CONTAINER_TOOLS_DIR}/pdf_extract.py {shlex.quote(path)} --pages 1-5"
        f" --tables  (or pdf_crop.py for drawings)"
        if doc_tools_enabled
        else "use python3 with pymupdf/pdfplumber/pypdf"
    )
    pages_est = len(re.findall(rb"/Type\s*/Page\b", data[:8 * 1024 * 1024]))
    extra = f", ~{pages_est} page(s)" if pages_est else ""
    return f"{path} is a PDF binary file ({size} bytes{extra}). Do NOT use read_file on PDFs; run: {hint}"
  if ext in (".xlsx", ".xlsm", ".xls"):
    hint = (
        f"python3 {CONTAINER_TOOLS_DIR}/xlsx_audit.py {shlex.quote(path)}  (or python3"
        " openpyxl/pandas)"
        if doc_tools_enabled
        else "use python3 with openpyxl or pandas"
    )
    return f"{path} is an Excel binary file ({size} bytes). Do NOT use read_file on spreadsheets; run: {hint}"
  if ext in (".docx", ".pptx"):
    return f"{path} is an Office binary file ({label}, {size} bytes). Inspect it with python3 (python-docx / python-pptx / zipfile)."
  if magic.startswith(b"PK\x03\x04") or ext == ".zip":
    return f"{path} is a ZIP-based binary file ({label}, {size} bytes). Inspect it with bash (`unzip -l {shlex.quote(path)}` or python3 zipfile)."
  return f"{path} is a binary file ({label}, {size} bytes); inspect it with bash (python3, unzip -l, ...)."


def clip(text: str, limit: int = TOOL_RESULT_CHARS) -> str:
  """Truncates `text` in the middle if it exceeds `limit` characters.

  Args:
    text: String to clip.
    limit: Maximum character length before truncation.

  Returns:
    The original string if within `limit`, or a middle-truncated string.
  """
  if len(text) <= limit:
    return text
  head = limit * 2 // 3
  return (
      f"{text[:head]}\n[... {len(text) - limit} characters cut"
      f" ...]\n{text[-(limit - head):]}"
  )


def parse_arguments(call: dict[str, Any]) -> dict[str, Any] | str:
  """Parses a tool call's arguments into a dict or returns an error string.

  Rewrites `call["arguments"]` as canonical JSON (`"{}"` when invalid) because
  endpoints reject conversations containing malformed tool-call arguments.

  Args:
    call: Tool-call dictionary with an `arguments` JSON string field.

  Returns:
    The parsed arguments dictionary, or an error string for the model.
  """

  def reject(constant):
    raise ValueError(f"{constant} is not valid JSON")

  try:
    args = json.loads(call["arguments"] or "{}", parse_constant=reject)
    if not isinstance(args, dict):
      raise ValueError("the arguments must be a JSON object")
    call["arguments"] = (
        json.dumps(args, ensure_ascii=False)
        .encode("utf-8", "replace")
        .decode("utf-8")
    )
    return args
  except ValueError as exc:
    call["arguments"] = "{}"
    return (
        f"error: the arguments are not a valid JSON object ({exc}); send the"
        " call again"
    )


def unique_name(name: str, taken: Any) -> str:
  """Truncates `name` to 64 chars and appends `_2`, `_3`, ... if in `taken`.

  Args:
    name: Desired function name.
    taken: Collection or mapping of already-used function names.

  Returns:
    A unique function name of at most 64 characters.
  """
  candidate, n = name[:64], 1
  while candidate in taken:
    n += 1
    candidate = f"{name[:63 - len(str(n))]}_{n}"
  return candidate


def visible(text: str) -> str:
  """Strips `<think>...</think>` reasoning blocks from `text`.

  Args:
    text: Assistant response content string.

  Returns:
    The trimmed response text with inline `<think>` blocks removed.
  """
  return re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S).strip()


def extra_fields(part: Any, known: set[str]) -> dict[str, Any]:
  """Extracts non-null extra fields from a streamed SDK object `part`.

  The OpenAI SDK stores undeclared provider fields in `part.model_extra`.

  Args:
    part: Streamed Pydantic model object (delta, tool call, or function).
    known: Set of standard field names to exclude.

  Returns:
    Dictionary of extra fields not in `known` whose values are not `None`.
  """
  fields = getattr(part, "model_extra", None) or {}
  return {k: v for k, v in fields.items() if k not in known and v is not None}


def merged(old: Any, new: Any, key: str = "") -> Any:
  """Merges a single delta's extra field value `new` into `old`.

  Merges dictionaries key-by-key, concatenates lists, and replaces scalars.
  Delegates `thinking_blocks` lists to `thinking_blocks()`.

  Args:
    old: Accumulated field value so far.
    new: Incoming delta field value.
    key: Field name being merged.

  Returns:
    The merged field value.
  """
  if key == "thinking_blocks" and isinstance(new, list):
    return thinking_blocks(old if isinstance(old, list) else [], new)
  if isinstance(old, dict) and isinstance(new, dict):
    return {**old, **{k: merged(old.get(k), v, k) for k, v in new.items()}}
  if isinstance(old, list) and isinstance(new, list):
    return old + new
  return new


def thinking_blocks(
    blocks: list[dict[str, Any]], new: list[Any]
) -> list[dict[str, Any]]:
  """Accumulates streamed Claude `thinking_blocks` deltas.

  Joins consecutive deltas into the current block until a `signature` closes it;
  redacted blocks (containing `data`) arrive whole and are kept separate.

  Args:
    blocks: Existing list of accumulated thinking blocks.
    new: New list of thinking block deltas from the stream chunk.

  Returns:
    Updated list of thinking block dictionaries.
  """
  out = [dict(b) for b in blocks]
  for b in new:
    if not isinstance(b, dict):
      continue
    last = out[-1] if out else None
    if (
        last is None
        or last.get("signature")
        or last.get("data")
        or b.get("data")
        or last.get("type") != b.get("type")
    ):
      out.append(dict(b))
      continue
    last["thinking"] = (last.get("thinking") or "") + (b.get("thinking") or "")
    if b.get("signature"):
      last["signature"] = b["signature"]
  return out


def signed(block: Any) -> bool:
  """Returns whether `block` has a `signature` or redacted `data` field.

  Args:
    block: Candidate thinking block dictionary.

  Returns:
    `True` if Claude will accept `block` in a subsequent turn, else `False`.
  """
  return isinstance(block, dict) and bool(
      block.get("signature") or block.get("data")
  )


def drop_thinking(
    message: dict[str, Any], unless: Any = lambda block: False
) -> dict[str, Any]:
  """Filters `thinking_blocks` in `message`, keeping blocks matching `unless`.

  Args:
    message: Assistant message dictionary to modify in place.
    unless: Predicate `unless(block)` returning `True` for blocks to keep.

  Returns:
    The modified `message` dictionary.
  """
  if isinstance(message.get("thinking_blocks"), list):
    message["thinking_blocks"] = [
        b for b in message["thinking_blocks"] if unless(b)
    ]
  fields = message.get("provider_specific_fields")
  if isinstance(fields, dict) and isinstance(
      fields.get("thinking_blocks"), list
  ):
    message["provider_specific_fields"] = {
        **fields,
        "thinking_blocks": [b for b in fields["thinking_blocks"] if unless(b)],
    }
  return message


def marked(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Returns the messages a Chat Completions call sends.

  For Claude, this is a copy whose system prompt and newest message carry
  `cache_control` (2 of Claude's 4 cache breakpoints), so every turn reads the
  conversation so far from the cache instead of paying for all of it again.
  The stored conversation stays as it is.

  Args:
    messages: The conversation so far.

  Returns:
    `messages` itself for other models, or the marked copy for Claude.
  """
  if not CACHE_MARK:
    out = []
    changed = False
    for m in messages:
      nm = m
      if "cache_control" in m:
        nm = {k: v for k, v in m.items() if k != "cache_control"}
        changed = True
      content = nm.get("content")
      if isinstance(content, list) and any(
          isinstance(b, dict) and "cache_control" in b for b in content
      ):
        nm = {
            **nm,
            "content": [
                {k: v for k, v in b.items() if k != "cache_control"}
                if isinstance(b, dict)
                else b
                for b in content
            ],
        }
        changed = True
      out.append(nm)
    return out if changed else messages
  out = list(messages)
  for i in {0, len(out) - 1}:
    m, content = out[i], out[i].get("content")
    if isinstance(content, str) and content:
      out[i] = {
          **m,
          "content": [{
              "type": "text",
              "text": content,
              "cache_control": {"type": "ephemeral"},
          }],
      }
    else:
      out[i] = {**m, "cache_control": {"type": "ephemeral"}}
  return out


def response_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Converts Chat Completions messages into Responses API input items.

  Assistant turns produced by the Responses API are replayed using their saved
  output items (including encrypted reasoning). Each function call takes its id
  and name from the turn's stored tool call, and its arguments as
  `parse_arguments` rewrote them.

  Args:
    messages: Conversation messages in Chat Completions format.

  Returns:
    The `input` list for a Responses API call.
  """
  items = []
  for m in messages:
    if m["role"] == "tool":
      items.append({
          "type": "function_call_output",
          "call_id": m["tool_call_id"],
          "output": m["content"],
      })
    elif m["role"] != "assistant":
      items.append({"role": m["role"], "content": m["content"]})
    elif "output_items" in m:
      calls = iter(m.get("tool_calls") or [])
      for item in m["output_items"]:
        call = None
        if item.get("type") == "function_call":
          call = next(calls, None)
        if call:
          item = {
              **item,
              "call_id": call["id"],
              "name": call["function"]["name"],
              "arguments": call["function"]["arguments"],
          }
        items.append(item)
    else:
      if m.get("content"):
        items.append({"role": "assistant", "content": m["content"]})
      items += [
          {
              "type": "function_call",
              "call_id": c["id"],
              "name": c["function"]["name"],
              "arguments": c["function"]["arguments"],
          }
          for c in m.get("tool_calls") or []
      ]
  return items


def chat_usage(usage: Any) -> Any:
  """Returns Responses API `usage` in the shape `record` and `report` read.

  Args:
    usage: A Responses API usage object, or None.

  Returns:
    An object with `prompt_tokens`, `completion_tokens` and
    `prompt_tokens_details.cached_tokens`, as Chat Completions reports them, or
    None.
  """
  if usage is None:
    return None
  details = getattr(usage, "input_tokens_details", None)
  out_details = getattr(usage, "output_tokens_details", None)
  return types.SimpleNamespace(
      prompt_tokens=usage.input_tokens or 0,
      completion_tokens=usage.output_tokens or 0,
      prompt_tokens_details=types.SimpleNamespace(
          cached_tokens=getattr(details, "cached_tokens", 0) or 0
      ),
      completion_tokens_details=types.SimpleNamespace(
          reasoning_tokens=getattr(out_details, "reasoning_tokens", 0) or 0
      ),
  )


class MCPServer(taskbridge.MCPClient):
  """Client wrapper for a single task MCP server and its discovered tools."""

  def __init__(self, session: taskbridge.Session, spec: dict[str, Any]):
    super().__init__(session, spec["url"], client="custom-harness")
    self.name = spec["name"]
    self.tools: list[dict[str, Any]] = []

  async def start(self) -> None:
    """Initializes the MCP session and fetches the server's tool list."""
    await self.initialize()
    self.tools = await self.list_tools()

  async def call(self, name: str, arguments: dict[str, Any]) -> str:
    """Calls tool `name` on the MCP server and formats the result as text.

    Args:
      name: Unprefixed MCP tool name on this server.
      arguments: Tool input arguments dictionary.

    Returns:
      Formatted text output (prefixed with `error: ` if `isError` is set).
    """
    result = await self.call_tool(name, arguments)
    parts = []
    content = (
        result.get("content") if isinstance(result.get("content"), list) else []
    )
    for item in content:
      kind = item.get("type") if isinstance(item, dict) else None
      if kind == "text":
        parts.append(str(item.get("text", "")))
      elif kind == "resource":
        parts.append(json.dumps(item.get("resource"))[:TOOL_RESULT_CHARS])
      elif kind == "resource_link":  # its uri, name and mimeType
        parts.append(json.dumps(item)[:TOOL_RESULT_CHARS])
      else:
        parts.append(f"[{kind or 'unknown'} content not shown]")
    if not parts and result.get("structuredContent") is not None:
      parts.append(json.dumps(result["structuredContent"]))
    text = "\n".join(parts) or "(no content)"
    return f"error: {text}" if result.get("isError") else text


class Reply:
  """Accumulates a streamed chat-completion response and its tool calls."""

  def __init__(self):
    self.text, self.reasoning, self.calls, self.usage, self.finish = (
        "",
        "",
        {},
        None,
        None,
    )
    self.extra = {}  # fields beyond DELTA_FIELDS, sent back with the message
    self._by_index, self._by_id, self._last = {}, {}, None

  def add_call(self, part: Any) -> None:
    """Adds one streamed tool-call delta to the accumulated calls.

    Groups deltas by `index`, or by `id` when an endpoint omits or reuses
    `index`. Deltas with neither continue the most recent call unless
    `_another_call` detects a new call boundary. Preserves provider-specific
    extra fields on both the call and its `function`.

    Args:
      part: Streamed tool-call delta object from a completion chunk.
    """
    index, call_id = (
        getattr(part, "index", None),
        getattr(part, "id", None) or "",
    )
    function = getattr(part, "function", None)
    name = (getattr(function, "name", None) or "") if function else ""
    key = self._by_index.get(index) if index is not None else None
    if (
        key is not None
        and call_id
        and self.calls[key]["id"] not in ("", call_id)
    ):
      key = None
    if (
        key is not None
        and not call_id
        and name
        and self._another_call(self.calls[key], name)
    ):
      key = None
    if key is None and call_id:
      key = self._by_id.get(call_id)
    if (
        key is None
        and index is None
        and not call_id
        and self._last is not None
        and not (name and self._another_call(self.calls[self._last], name))
    ):
      key = self._last
    if key is None:
      key = len(self.calls)
      self.calls[key] = {
          "id": "",
          "name": "",
          "arguments": "",
          "extra": {},
          "function_extra": {},
      }
    if index is not None:
      self._by_index[index] = key
    if call_id:
      self._by_id[call_id] = key
    call = self.calls[key]
    call["id"] = call["id"] or call_id
    call["name"] = call["name"] or name
    call["arguments"] += (
        (getattr(function, "arguments", None) or "") if function else ""
    )
    call["extra"] = merged(call["extra"], extra_fields(part, CALL_FIELDS))
    if function:
      call["function_extra"] = merged(
          call["function_extra"], extra_fields(function, FUNCTION_FIELDS)
      )
    self._last = key

  @staticmethod
  def _another_call(call: dict[str, Any], name: str) -> bool:
    """Checks whether a nameless-ID delta for `name` starts a new tool call.

    Returns `True` when `call` already has a function name and either `name`
    differs or `call["arguments"]` is already a complete JSON object.

    Args:
      call: Currently accumulating tool-call dictionary.
      name: Function name on the incoming delta.

    Returns:
      `True` if the delta begins a separate tool call, else `False`.
    """
    if not call["name"]:
      return False
    if name != call["name"]:
      return True
    try:
      return isinstance(json.loads(call["arguments"]), dict)
    except ValueError:
      return False

  def message(self) -> dict[str, Any]:
    """Builds the assistant message dict for the conversation history.

    Preserves provider-specific fields while stripping unsigned thinking blocks
    that Claude would reject.

    Returns:
      The formatted assistant message dictionary.
    """
    message = {**self.extra, "role": "assistant", "content": self.text or None}
    if self.calls:
      message["tool_calls"] = [
          {
              **c["extra"],
              "id": c["id"],
              "type": "function",
              "function": {
                  **c["function_extra"],
                  "name": c["name"],
                  "arguments": c["arguments"],
              },
          }
          for c in self.calls.values()
      ]
    if self.reasoning:
      message["reasoning_content"] = self.reasoning
    return drop_thinking(message, unless=signed)


class OutOfTime(Exception):  # pylint: disable=g-bad-exception-name
  """Raised when retrying a failed model call would exceed the time budget."""


class CutOff(asyncio.TimeoutError):  # pylint: disable=g-bad-exception-name
  """Raised when a streamed reply is cut off by its per-call deadline."""


class StreamBadRequest(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """Raised when an SSE stream reports a non-retryable bad request error.

  OpenAI streams report errors via `type` and `code` strings (such as
  `invalid_request_error` or `context_length_exceeded`) instead of an HTTP 400
  status. Treating them as 400-equivalent allows `remedy()` to adjust the
  request rather than retrying it unchanged.
  """


# `type` or `code` values of an in-stream error that mark a bad request
BAD_REQUEST = frozenset({
    "invalid_request_error",
    "context_length_exceeded",
    "invalid_value",
    "invalid_prompt",
})


def stream_error(error: Any) -> openai.OpenAIError:
  """Classifies an in-stream error object as a bad request or a truncated stream.

  Args:
    error: Error object or dict reported inside an SSE stream.

  Returns:
    `StreamBadRequest` if the error type, code, or message indicates an invalid
    request or context overflow; otherwise `StreamCut` so the call is retried.
  """
  def field(name: str) -> Any:
    if isinstance(error, dict):
      return error.get(name)
    return getattr(error, name, None)

  message = str(field("message") or "")
  named = {field("type"), field("code")} & BAD_REQUEST
  if named or CONTEXT_FULL.search(message):
    return StreamBadRequest(message)
  return StreamCut(f"the stream reported an error: {message}")


class StreamCut(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """Raised when an SSE stream ends before reporting a finish reason.

  Indicates a dropped connection, proxy timeout, or transient in-stream error.
  The partial response is discarded and the call is retried.
  """


class Agent:
  """Manages the conversation, tool execution, and context compaction loop."""

  def __init__(self, session: taskbridge.Session):
    self.session = session
    self.tools = list(TOOLS)
    self.mcp: dict[str, tuple[MCPServer, dict[str, Any]]] = {}
    self.messages: list[dict[str, Any]] = []
    self.prompt_tokens = 0
    # Modular v1 feature flags (read at init so tests/ablations can toggle cleanly)
    self.enable_inventory = _env_bool("ENABLE_INVENTORY", True)
    self.enable_doc_tools = _env_bool("ENABLE_DOC_TOOLS", True)
    self.enable_mcp_filter = _env_bool("ENABLE_MCP_FILTER", True)
    self.mcp_filter_threshold = _env_int(
        "MCP_FILTER_THRESHOLD", DEFAULT_MCP_FILTER_THRESHOLD, minimum=1
    )
    self.enable_verify_gate = _env_bool("ENABLE_VERIFY_GATE", True)
    self.max_repair_rounds = _env_int("MAX_REPAIR_ROUNDS", 2, minimum=0)
    self.tool_result_chars = _env_int("TOOL_RESULT_CHARS", 15_000, minimum=1000)
    self.repair_round = 0
    self.last_exec_failed = False
    self.last_exec_snippet = ""
    self._spill_idx = 0
    self.doc_tools_staged = False
    self.mcp_filtered = False
    # Each call asks for output_limit(): output_ceiling (MAX_OUTPUT_TOKENS,
    # lowered by shrink_output when the endpoint refuses that many), or less
    # when the context window has less room beside the prompt.
    self.output_ceiling = int(
        os.environ.get("MAX_OUTPUT_TOKENS")
        or os.environ.get("MAX_TOKENS")
        or "32768"
    )
    self.context_window: int | None = None  # learned from a context-full error
    self.max_output = self.output_ceiling  # the limit the last call asked for
    self.profile = PROFILE
    self.token_limit = (
        "max_tokens"
        if self.profile in ("gemini-hydrogen", "nim")
        else "max_completion_tokens"
    )
    # empty on NIM unless explicitly enabled, or once an endpoint refuses it
    self.effort = build_effort(
        self.profile, MODEL, os.environ.get("REASONING_EFFORT")
    )
    self.extra_body = build_extra_body(self.profile)
    self.stream_enabled = STREAM_RESPONSES
    self.pacer = RPMPacer(
        resolve_rpm(self.profile, os.environ.get("NIM_MAX_RPM"))
    )
    # whether calls go to the Responses API rather than Chat Completions
    self.responses = MODEL.lower().startswith(RESPONSES_MODELS)
    self.finish_margin = FINISH_MARGIN_SEC

  async def stage_doc_tools(self) -> list[str]:
    """Stages offline PDF/XLSX CLI helpers into `/tmp/ple_tools/` in task container."""
    if not self.enable_doc_tools:
      return []
    staged: list[str] = []
    for fname in DOC_TOOL_FILES:
      local_path = os.path.join(LOCAL_TOOLS_DIR, fname)
      if not os.path.isfile(local_path):
        await self.session.log(f"doc_tools: missing local helper {local_path}")
        continue
      try:
        with open(local_path, "r", encoding="utf-8") as fh:
          content = fh.read()
        target = posixpath.join(CONTAINER_TOOLS_DIR, fname)
        await self.session.write_file(target, content)
        staged.append(target)
      except (OSError, taskbridge.TaskError) as exc:
        await self.session.log(f"doc_tools: failed to stage {fname}: {exc}")
    if staged:
      self.doc_tools_staged = True
      await self.session.log(f"doc_tools: staged {len(staged)} helper(s) to {CONTAINER_TOOLS_DIR}")
    return staged

  async def build_inventory(self) -> str:
    """Runs the read-only Phase 0 workspace manifest probe in the task container."""
    if not self.enable_inventory:
      return ""
    try:
      script_path = "/tmp/ple_phase0_inventory.py"
      await self.session.write_file(script_path, INVENTORY_SCRIPT)
      res = await self.session.exec(
          f"python3 {script_path} {shlex.quote(self.session.workdir)}", 60
      )
      if res.get("exit_code") == 0 and (res.get("output") or "").strip():
        return clip(res["output"].strip(), max(self.tool_result_chars, 24_000))
      await self.session.log(
          f"inventory: exit={res.get('exit_code')} output={(res.get('output') or '')[:200]}"
      )
    except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
      await self.session.log(f"inventory: skipped ({exc})")
    return ""

  async def run(self) -> str:
    """Runs the agent tool-calling loop until the task is complete.

    Returns:
      The final summary message produced by the agent.
    """
    mcp = await self.connect_mcp()
    if self.enable_doc_tools:
      await self.stage_doc_tools()
    manifest = await self.build_inventory() if self.enable_inventory else ""
    left = self.session.time_left()
    # time kept for the final summary: FINISH_MARGIN_SEC, or a quarter of a
    # short task's time
    self.finish_margin = (
        FINISH_MARGIN_SEC
        if left is None
        else min(FINISH_MARGIN_SEC, max(left, 0) / 4)
    )
    minutes_str = f"{int(left / 60)} minutes" if left else "unlimited time"
    # Keep SYSTEM strictly static across sessions so implicit prefix caching
    # (e.g. Gemini 4 Hydrogen) hits cleanly. Dynamic session context lives in
    # the immutable first user block (preserved across compaction).
    user_parts = [
        self.session.instruction,
        f"\n\n---\n## Session Context\n- Working directory: `{self.session.workdir}`\n- Time budget: ~{minutes_str} (remaining time is shown after tool outputs).",
    ]
    if self.doc_tools_staged:
      user_parts.append(
          f"- Offline helper CLIs staged at `{CONTAINER_TOOLS_DIR}/`: "
          "`pdf_extract.py`, `pdf_crop.py`, `xlsx_audit.py`."
      )
    if manifest:
      user_parts.append("\n\n" + manifest)
    self.messages = [
        {"role": "system", "content": SYSTEM.format(mcp=mcp)},
        {"role": "user", "content": "".join(user_parts)},
    ]
    # head: the text of an answer cut off at the output limit
    nudges, head = 0, ""
    while True:
      left = self.session.time_left()
      if left is not None and left < self.finish_margin:
        return await self.finish("Time is almost up.")
      try:
        reply = await self.complete(head=head)
      except OutOfTime:
        return await self.finish(
            "Time is almost up, and the model is not answering."
        )
      # what it streamed is the answer if the summary call fails too
      except CutOff:
        return await self.finish("Time is almost up.")
      arguments = [parse_arguments(call) for call in reply.calls.values()]
      if reply.text or reply.calls:
        # A turn with neither (its output went to hidden reasoning, or a content
        # filter stopped it) is not sent back: endpoints refuse an assistant
        # message with null content and no tool calls.
        self.messages.append(reply.message())
      text = visible(head + reply.text)
      if text:
        self.session.final_message = text
      if not reply.calls:
        if visible(reply.text) and reply.finish == "length":
          # cut off at the output limit: ask for the rest, and reset the
          # empty-turn count
          nudges, head = 0, head + reply.text
          self.messages.append({
              "role": "user",
              "content": (
                  f"Your reply was cut off at the {self.max_output}-token"
                  " output limit. Continue where it stopped, and put long"
                  " content in files with write_file rather than in a reply."
              ),
          })
          continue
        if visible(reply.text):
          can_verify = (
              self.enable_verify_gate
              and self.repair_round < self.max_repair_rounds
              and (left is None or left > self.finish_margin + 60)
          )
          if can_verify:
            feedback = await self.verify_deliverables()
            if feedback:
              self.repair_round += 1
              nudges, head = 0, ""
              await self.session.log(
                  f"verify_gate: repair round {self.repair_round}/{self.max_repair_rounds}"
              )
              self.messages.append({
                  "role": "user",
                  "content": (
                      f"[Pre-done Verifier Gate — repair round {self.repair_round}/{self.max_repair_rounds}]\n"
                      f"{feedback}\n\n"
                      "Fix every blocking issue above, re-run verification checks, "
                      "and then provide your concise final summary."
                  ),
              })
              continue
          return text or self.session.final_message
        if nudges >= 2:
          return text or self.session.final_message
        nudges += 1  # only consecutive empty turns end the run
        self.messages.append({
            "role": "user",
            "content": (
                "Continue the task; when it is done, answer with "
                "your summary of the deliverables."
            ),
        })
        continue
      nudges, head = 0, ""
      for call, args in zip(reply.calls.values(), arguments):
        result = (
            await self.run_tool(call["name"], args)
            if isinstance(args, dict)
            else args
        )
        if reply.finish == "length" and isinstance(args, str):
          result += (
              f" Your reply hit the {self.max_output}-token output limit; write"
              " large files in parts."
          )
        self.messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": result}
        )
      left = self.session.time_left()
      if left is not None:
        self.messages[-1]["content"] += f"\n[{int(left // 60)} minutes left]"
      if self.prompt_tokens > self.compact_at():
        await self.compact()

  async def verify_deliverables(self) -> str:
    """Runs deterministic pre-`done` checks; returns repair feedback or empty string."""
    issues: list[str] = []
    warnings: list[str] = []
    if self.last_exec_failed:
      issues.append(
          f"Your last bash command exited non-zero: {self.last_exec_snippet[:240]}"
      )
    candidates = extract_output_candidates(self.session.instruction)
    units = extract_prompt_units(self.session.instruction)
    if candidates or units:
      try:
        script_path = "/tmp/ple_verify_gate.py"
        await self.session.write_file(script_path, VERIFY_SCRIPT)
        payload = json.dumps({
            "root": self.session.workdir,
            "candidates": candidates,
            "units": units,
            "tools_dir": CONTAINER_TOOLS_DIR,
        })
        res = await self.session.exec(
            f"python3 {script_path} {shlex.quote(payload)}", 90
        )
        if res.get("exit_code") == 0 and (res.get("output") or "").strip():
          # Parse last JSON line in case a tool printed noise.
          last_line = res["output"].strip().splitlines()[-1]
          data = json.loads(last_line)
          issues.extend(data.get("issues") or [])
          warnings.extend(data.get("warnings") or [])
      except (taskbridge.TaskError, ValueError, RuntimeError) as exc:
        await self.session.log(f"verify_gate: script skipped ({exc})")
    if not issues:
      if warnings:
        await self.session.log(
            "verify_gate: passed with warnings: " + "; ".join(warnings[:5])
        )
      return ""
    lines = ["Blocking issues found before finishing:"]
    for item in issues[:12]:
      lines.append(f"- [FAIL] {item}")
    for w in warnings[:6]:
      lines.append(f"- [WARN] {w}")
    return "\n".join(lines)

  async def finish(self, why: str) -> str:
    """Prompts the model for a final summary without tools when time is up.

    Args:
      why: Reason string prepended to the wrap-up prompt.

    Returns:
      The final summary text, falling back to `self.session.final_message`.
    """
    self.messages.append({
        "role": "user",
        "content": (
            f"{why} Stop working now and answer with your final "
            "summary: what you delivered, where, and the key results."
        ),
    })
    left = self.session.time_left()
    # the summary call gets taskbridge.time_share(left, 30) seconds, and at
    # least 5
    reserve = (
        0 if left is None else left - max(5, taskbridge.time_share(left, 30))
    )
    try:
      text = visible(
          (
              await self.complete(tool_choice="none", reserve=reserve, head="")
          ).text
      )
    except (CutOff, openai.OpenAIError, OutOfTime):
      text = ""
    return text or self.session.final_message

  async def connect_mcp(self) -> str:
    """Connects to the task's MCP servers and registers their tools.

    When `ENABLE_MCP_FILTER=1` and tool count exceeds `MCP_FILTER_THRESHOLD`
    (or schema/count hits endpoint limits), exposes compact lazy discovery
    meta-tools (`mcp_search`, `mcp_describe`, `mcp_call`) and puts only server
    names + counts in the static prompt.

    Returns:
      The system-prompt section describing the available MCP tools.
    """
    for spec in self.session.mcp_servers:
      server = MCPServer(self.session, spec)
      try:
        await server.start()
      except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
        await self.session.log(f"MCP server {server.name} unavailable: {exc}")
        continue
      for t in server.tools:
        name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{t['name']}")
        self.mcp[unique_name(name, self.mcp)] = (server, t)
      await self.session.log(
          f"MCP server {server.name}: {len(server.tools)} tools"
      )
    if not self.mcp:
      return ""
    functions = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": (t.get("description") or t["name"])[:1024],
                "parameters": (
                    {
                        k: v
                        for k, v in (t.get("inputSchema") or {}).items()
                        if k != "$schema"
                    }
                    or {"type": "object", "properties": {}}
                ),
            },
        }
        for name, (_, t) in self.mcp.items()
    ]
    over_endpoint = (
        len(json.dumps(functions)) > DIRECT_MCP_CHARS
        or len(self.tools) + len(functions) > MAX_TOOLS
    )
    over_filter = (
        self.enable_mcp_filter and len(self.mcp) > self.mcp_filter_threshold
    )
    if not over_endpoint and not over_filter:
      self.tools += functions
      return MCP_DIRECT
    if self.enable_mcp_filter:
      self.mcp_filtered = True
      self.tools += MCP_FILTERED_TOOLS
      counts: dict[str, int] = {}
      for _, (server, _) in self.mcp.items():
        counts[server.name] = counts.get(server.name, 0) + 1
      summary = ", ".join(
          f"{s} ({n} tools)" for s, n in sorted(counts.items())
      )
      return MCP_FILTERED_CATALOG.format(
          catalog=f"Total: {len(self.mcp)} tools — {summary}"
      )
    self.tools += MCP_TOOLS
    servers: dict[str, list[str]] = {}
    for name, (server, _) in self.mcp.items():
      servers.setdefault(server.name, []).append(name)
    return MCP_CATALOG.format(
        catalog="\n".join(
            f"{s}: {', '.join(names)}" for s, names in servers.items()
        )
    )

  def search_mcp(
      self,
      query: str = "",
      server: str = "",
      offset: int = 0,
      limit: int = 15,
  ) -> str:
    """Paginated keyword/server search over registered MCP tools."""
    server_f = (server or "").strip().lower()
    offset = max(0, int(offset or 0))
    limit = max(1, min(40, int(limit or 15)))
    words = [w for w in re.split(r"[^a-z0-9]+", (query or "").lower()) if w]
    pool = [
        item
        for item in sorted(self.mcp.items(), key=lambda kv: kv[0])
        if not server_f or item[1][0].name.lower() == server_f
    ]
    if words:
      def score(item):
        name, (_, t) = item
        text = f"{name} {t.get('description') or ''}".lower()
        return (
            ((query or "").strip() == name) * 100
            + sum(w in name.lower() for w in words) * 3
            + sum(w in text for w in words)
        )
      matches = [
          item
          for item in sorted(pool, key=score, reverse=True)
          if score(item) > 0
      ]
    else:
      matches = pool
    total = len(matches)
    if total == 0:
      servers = sorted({srv.name for srv, _ in self.mcp.values()})
      return f"no tool matches query={query!r} server={server!r}; servers: {', '.join(servers)}"
    page = matches[offset : offset + limit]
    lines = [
        f"Showing {offset + 1}-{offset + len(page)} of {total} matching MCP tool(s):"
    ]
    for name, (srv, t) in page:
      desc = " ".join(str(t.get("description") or t["name"]).split())[:140]
      lines.append(f"- {name} [{srv.name}]: {desc}")
    if offset + len(page) < total:
      lines.append(
          f"(next_offset={offset + len(page)}; call mcp_search with offset={offset + len(page)} to see more)"
      )
    lines.append("Call mcp_describe with exact tool name(s) for JSON schemas.")
    return "\n".join(lines)

  def describe_mcp(self, names: Any) -> str:
    """Returns descriptions and parameter schemas for exact MCP tool names."""
    if isinstance(names, str):
      req_names = [names]
    elif isinstance(names, list):
      req_names = [str(n) for n in names if n]
    else:
      return "error: names must be a list of tool name strings"
    found: list[str] = []
    missing: list[str] = []
    for n in req_names[:12]:
      if n not in self.mcp:
        missing.append(n)
        continue
      _, t = self.mcp[n]
      found.append(
          f"{n}: {(t.get('description') or '')[:600]}\nparameters:"
          f" {json.dumps(t.get('inputSchema') or {})}"
      )
    if not found:
      return f"no matching MCP tool(s): {missing}; call mcp_search first"
    while len(found) > 1 and len("\n\n".join(found)) > self.tool_result_chars:
      found.pop()
    out = "\n\n".join(found)
    if missing:
      out += f"\n\n(not found: {missing})"
    return out

  def find_mcp(self, query: str) -> str:
    """Finds MCP tools matching `query` and formats their schemas."""
    words = [w for w in re.split(r"[^a-z0-9]+", query.lower()) if w]

    def score(item):
      name, (_, t) = item
      text = f"{name} {t.get('description') or ''}".lower()
      return (
          (query == name) * 100
          + sum(w in name.lower() for w in words) * 3
          + sum(w in text for w in words)
      )

    best = [
        item
        for item in sorted(self.mcp.items(), key=score, reverse=True)[:8]
        if score(item) > 0
    ]
    if not best:
      return (
          f"no tool matches {query!r}; use mcp_search to browse available tools"
      )
    found = [
        f"{name}: {(t.get('description') or '')[:400]}\nparameters:"
        f" {json.dumps(t.get('inputSchema') or {})}"
        for name, (_, t) in best
    ]
    while len(found) > 1 and len("\n\n".join(found)) > self.tool_result_chars:
      found.pop()
    return "\n\n".join(found)

  async def format_tool_result(self, text: str, tool_name: str = "tool") -> str:
    """Spills oversized tool outputs (> `tool_result_chars`) to `/tmp/` with preview."""
    limit = self.tool_result_chars
    if len(text) <= limit:
      return text
    self._spill_idx += 1
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", tool_name)[:24] or "tool"
    spill_path = f"/tmp/ple_spill_{self._spill_idx}_{safe}.txt"
    head = limit * 2 // 3
    tail = limit - head
    try:
      await self.session.write_file(spill_path, text)
      return (
          f"{text[:head]}\n"
          f"[... {len(text) - limit} characters spilled to {spill_path}"
          f" ({len(text)} total chars) — inspect with bash (head/tail/rg/python3) ...]\n"
          f"{text[-tail:]}"
      )
    except (taskbridge.TaskError, OSError, RuntimeError):
      return clip(text, limit)

  async def complete(
      self,
      tool_choice: str = "auto",
      reserve: float | None = None,
      head: str | None = None,
  ) -> Reply:
    """Streams one model completion with retries and context-limit recovery.

    Stops streaming `reserve` seconds before the task deadline. Automatically
    adapts token limit parameters, shrinks output ceilings, or compacts the
    conversation when the endpoint reports a context-length error.

    Args:
      tool_choice: OpenAI `tool_choice` value (`"auto"` or `"none"`).
      reserve: Seconds before the task deadline at which to cut off the call.
      head: Prefix text from a prior length-truncated reply, if continuing.

    Returns:
      The completed `Reply` object.

    Raises:
      OutOfTime: If a transient error occurs and there is not enough time left
        to wait and retry.
      CutOff: If the response is still streaming when `reserve` is reached.
      openai.APIError: If a non-retryable API error occurs or retries are
        exhausted.
      StreamCut: If every stream, retries included, ends without a finish
        reason.
    """
    reserve = self.finish_margin if reserve is None else reserve
    attempt_429 = 0
    attempt_other = 0
    stream_drops = 0
    use_stream = self.stream_enabled
    while True:
      await self.pacer.wait(self.session.time_left, reserve)
      is_429 = False
      retry_after: float | None = None
      try:
        reply = await self.stream(
            self.messages, tool_choice, reserve, head, use_stream=use_stream
        )
        if reply.finish is None:
          raise StreamCut("the stream ended without a finish reason")
        if reply.finish != "length":
          for call in reply.calls.values():
            raw_args = call.get("arguments") or ""
            if raw_args:
              try:
                json.loads(raw_args)
              except json.JSONDecodeError as exc:
                raise StreamCut(
                    f"incomplete tool_call JSON arguments: {exc}"
                ) from exc
        await self.record(reply)
        return reply
      except openai.APIStatusError as exc:
        if exc.status_code == 400 and await self.remedy(str(exc)):
          continue
        if not (exc.status_code in (408, 409, 429) or exc.status_code >= 500):
          raise
        is_429 = exc.status_code == 429
        if is_429:
          retry_after = parse_retry_after(exc)
        failure = exc
      except StreamBadRequest as exc:
        if await self.remedy(str(exc)):
          continue
        raise
      # a connection error, a timeout, or a stream that errored or ended early
      except (openai.APIError, StreamCut) as exc:
        if isinstance(exc, StreamCut) and use_stream:
          stream_drops += 1
          if stream_drops >= 2:
            use_stream = False
            await self.session.log(
                "2 consecutive stream drops; falling back to non-streaming"
            )
        failure = exc
      if is_429:
        if attempt_429 >= MAX_429_ATTEMPTS:
          raise failure
        wait = backoff_delay(
            attempt_429,
            base=BACKOFF_BASE_SEC,
            cap=BACKOFF_CAP_SEC,
            retry_after=retry_after,
        )
        attempt_429 += 1
      else:
        if attempt_other >= MAX_TRANSIENT_ATTEMPTS:
          raise failure
        wait = backoff_delay(
            attempt_other, base=BACKOFF_BASE_SEC, cap=BACKOFF_CAP_SEC
        )
        attempt_other += 1
      left = self.session.time_left()
      if left is not None and left - wait < reserve:
        await self.session.log(
            f"model call failed ({str(failure)[:300]}); no time left to wait"
            f" {wait:.1f}s"
        )
        raise OutOfTime(str(failure)[:300]) from failure
      await self.session.log(
          f"model call failed ({str(failure)[:300]}); again in {wait:.1f}s"
      )
      await asyncio.sleep(wait)

  async def remedy(self, error: str) -> bool:
    """Adjusts request parameters for the next call after a bad request.

    Args:
      error: The error message returned by a 400 response or stream failure.

    Returns:
      True if the request parameters were adjusted and the call can be retried.
    """
    if CONTEXT_FULL.search(error):
      # The conversation does not fit. Try in this order:
      # 1. fewer output tokens, when the error shows that alone makes room
      #    (restored as the prompt shrinks);
      # 2. compact() what the model has already read;
      # 3. fewer output tokens anyway, when the error did not give the
      #    prompt's size;
      # 4. cut_unread(), the tool results the model has not read yet.
      sent, measured = self.max_output, self.learn_context(error)
      if (
          measured
          and self.room() >= MIN_OUTPUT
          and self.output_limit() < sent
      ):
        return True
      return bool(
          await self.compact(force=True)
          or (not measured and self.output_limit() < sent)
          or self.cut_unread()
      )
    return (
        self.use_responses(error)
        or self.use_max_tokens(error)
        or self.drop_effort(error)
        or self.drop_extra_body(error)
        or self.shrink_output(error)
    )

  def drop_extra_body(self, error: str) -> bool:
    """Drops `extra_body` kwargs (e.g. `chat_template_kwargs`) if rejected."""
    if not self.extra_body:
      return False
    if not re.search(
        r"chat_template_kwargs|enable_thinking|force_nonempty_content|extra_body",
        error,
        re.I,
    ):
      return False
    self.extra_body = {}
    return True

  def use_responses(self, error: str) -> bool:
    """Switches to the Responses API if a Chat Completions 400 points there.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if calls now go to the Responses API.
    """
    if self.responses or not RESPONSES_ONLY.search(error):
      return False
    self.responses = True
    return True

  def use_max_tokens(self, error: str) -> bool:
    """Switches to `max_tokens` if `error` rejects `max_completion_tokens`.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if the token limit parameter was switched to `max_tokens`.
    """
    if (
        self.token_limit != "max_completion_tokens"
        or "max_completion_tokens" not in error
        or not UNSUPPORTED.search(error)
    ):
      return False
    self.token_limit = "max_tokens"
    return True

  def drop_effort(self, error: str) -> bool:
    """Stops sending `reasoning_effort` once an endpoint refuses it.

    A model without reasoning, or a server that does not know the parameter,
    answers `400` naming it (`reasoning.effort` on the Responses API).

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if `reasoning_effort` was being sent and is now dropped.
    """
    if not self.effort or not re.search(r"reasoning[._]effort", error):
      return False
    self.effort = {}
    return True

  def shrink_output(self, error: str) -> bool:
    """Lowers `output_ceiling` when `error` indicates a smaller output limit.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if `output_ceiling` was reduced, else `False`.
    """
    if UNSUPPORTED.search(error):
      return False
    limit = re.search(r"(\d+)\s*\(exclusive\)", error)
    stated = re.search(
        r"at most (\d+)|(\d+), which is the maximum|maximum (?:allowed"
        r" )?(?:number of )?(?:output|"
        r"completion) tokens (?:is |of )?(\d+)",
        error,
        re.I,
    )
    if limit:
      new = int(limit.group(1)) - 1
    elif stated:
      new = int(next(g for g in stated.groups() if g))
    elif re.search(
        r"max_?(completion_)?tokens|maxOutputTokens|output tokens", error, re.I
    ):
      new = self.max_output // 2
    else:
      return False
    if new >= self.max_output or new < MIN_OUTPUT:
      return False
    self.output_ceiling = new
    return True

  def learn_context(self, error: str) -> bool:
    """Extracts context window and prompt token counts from `error`.

    Args:
      error: Error message string from a context-length `APIStatusError`.

    Returns:
      `True` if both `context_window` and `prompt_tokens` are now known.
    """
    window, prompt = WINDOW_RE.search(error), PROMPT_RE.search(error)
    if window:
      self.context_window = int(next(g for g in window.groups() if g))
    if prompt:
      self.prompt_tokens = int(next(g for g in prompt.groups() if g))
    return bool(prompt and self.context_window)

  def room(self) -> int | None:
    """Returns remaining output token capacity in the known context window.

    Returns:
      Available tokens beside the prompt, or `None` if the window size is
      unknown.
    """
    return (
        self.context_window - self.prompt_tokens - CONTEXT_MARGIN
        if self.context_window
        else None
    )

  def output_limit(self) -> int:
    """Computes the max output tokens to request on the next completion call.

    Returns:
      `output_ceiling`, clamped down to `room()` when known (never below
      `MIN_OUTPUT`).
    """
    room = self.room()
    return (
        self.output_ceiling
        if room is None
        else max(MIN_OUTPUT, min(self.output_ceiling, room))
    )

  def compact_at(self) -> int:
    """Returns the prompt token threshold at which to trigger compaction.

    Returns:
      `COMPACT_AT_TOKENS`, or a lower threshold when the known context window
      requires more room for output.
    """
    if not self.context_window:
      return COMPACT_AT_TOKENS
    room = min(self.output_ceiling, self.context_window // 2)
    return max(
        self.context_window // 4,
        min(COMPACT_AT_TOKENS, self.context_window - room - CONTEXT_MARGIN),
    )

  def estimate_prompt_tokens(self) -> int:
    """Estimates prompt token count at four JSON characters per token.

    Skips `output_items`, which repeat a Responses API turn's text and calls
    plus encrypted reasoning whose length does not track its token count.

    Returns:
      Estimated number of tokens in `self.messages`.
    """
    return (
        sum(
            len(json.dumps({k: v for k, v in m.items() if k != "output_items"}))
            for m in self.messages
        )
        // 4
    )

  async def stream(
      self,
      messages: list[dict[str, Any]],
      tool_choice: str,
      reserve: float,
      head: str | None = None,
      use_stream: bool = True,
  ) -> Reply:
    """Calls Chat Completions (streaming or non-streaming) up to `reserve` before end.

    If `head` is provided and the stream is cut off or cancelled, updates
    `self.session.final_message` with `visible(head + reply.text)`.

    Args:
      messages: Conversation message list to send.
      tool_choice: OpenAI `tool_choice` setting (`"auto"` or `"none"`).
      reserve: Seconds to hold back before the session deadline.
      head: Prefix text from an earlier truncated response, or `None`.
      use_stream: Whether to stream SSE chunks (`False` for non-streaming).

    Returns:
      The accumulated `Reply` instance.

    Raises:
      CutOff: If the stream times out at `left - reserve`.
      asyncio.CancelledError: If the task is cancelled during streaming.
    """
    left = self.session.time_left()
    self.max_output = self.output_limit()
    reply = Reply()

    async def read():
      if self.responses:
        await self.respond(reply, messages, tool_choice)
        return
      req: dict[str, Any] = {
          "model": MODEL,
          "messages": marked(messages),
          "tools": self.tools,
          "tool_choice": tool_choice,
          **self.effort,
          self.token_limit: self.max_output,
      }
      if self.extra_body:
        req["extra_body"] = self.extra_body
      if not use_stream:
        resp = await client.chat.completions.create(**req, stream=False)
        reply.usage = getattr(resp, "usage", None)
        choices = getattr(resp, "choices", None) or []
        if not choices:
          return
        choice = choices[0]
        reply.finish = getattr(choice, "finish_reason", None)
        msg = getattr(choice, "message", None)
        if msg is None:
          return
        reply.text = getattr(msg, "content", None) or ""
        reply.reasoning = (
            getattr(msg, "reasoning_content", None)
            or getattr(msg, "reasoning", None)
            or ""
        )
        reply.extra = merged(reply.extra, extra_fields(msg, DELTA_FIELDS))
        for part in getattr(msg, "tool_calls", None) or []:
          reply.add_call(part)
        return
      stream = await client.chat.completions.create(
          **req,
          stream=True,
          stream_options={"include_usage": True},
      )
      async for chunk in stream:
        reply.usage = chunk.usage or reply.usage
        if not chunk.choices:
          continue
        delta = chunk.choices[0].delta
        reply.finish = chunk.choices[0].finish_reason or reply.finish
        reply.text += delta.content or ""
        reply.reasoning += (
            getattr(delta, "reasoning_content", None)
            or getattr(delta, "reasoning", None)
            or ""
        )
        reply.extra = merged(reply.extra, extra_fields(delta, DELTA_FIELDS))
        for part in delta.tool_calls or []:
          reply.add_call(part)

    try:
      await asyncio.wait_for(read(), None if left is None else left - reserve)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
      if head is not None:
        self.session.final_message = (
            visible(head + reply.text) or self.session.final_message
        )
      if isinstance(exc, asyncio.CancelledError):
        raise
      raise CutOff() from None
    except openai.APIError as exc:
      # the SDK raises an error sent inside a chat stream as an APIError
      said = {
          "message": getattr(exc, "message", None) or str(exc),
          "type": getattr(exc, "type", None),
          "code": getattr(exc, "code", None),
      }
      if isinstance(exc, openai.APIStatusError) or isinstance(
          stream_error(said), StreamCut
      ):
        raise
      raise StreamBadRequest(said["message"]) from exc
    for n, call in reply.calls.items():
      call["id"] = call["id"] or f"call_{n}_{len(self.messages)}"
      # some open models leak chat-template tokens into it
      call["name"] = call["name"].split("<|")[0].strip()
    return reply

  async def respond(
      self, reply: Reply, messages: list[dict[str, Any]], tool_choice: str
  ) -> None:
    """Streams a single Responses API call into `reply`.

    Keeps the conversation in Chat Completions format and converts it on each
    call via `response_input`. Because `store=False`, each response's output
    items (including encrypted reasoning) are saved and echoed back on
    subsequent turns. If the stream ends before `response.completed` or
    `response.incomplete`, `reply.finish` remains `None` so the call is retried.

    Args:
      reply: The `Reply` to populate as events arrive.
      messages: Conversation message list to send.
      tool_choice: `"auto"` or `"none"`.

    Raises:
      StreamCut: If the stream reports a transient error.
      StreamBadRequest: If the stream reports a non-retryable bad request.
    """
    effort = self.effort.get("reasoning_effort")
    stream = await client.responses.create(
        model=MODEL,
        input=response_input(messages),
        tools=[
            {"type": "function", **t["function"], "strict": False}
            for t in self.tools
        ],
        tool_choice=tool_choice,
        stream=True,
        store=False,
        include=["reasoning.encrypted_content"],
        max_output_tokens=self.max_output,
        **({"reasoning": {"effort": effort}} if effort else {}),
    )
    async for event in stream:
      kind = getattr(event, "type", "")
      if kind == "response.output_text.delta":
        reply.text += event.delta or ""
      elif kind in ("error", "response.failed"):
        raise stream_error(
            getattr(getattr(event, "response", None), "error", None) or event
        )
      elif kind in ("response.completed", "response.incomplete"):
        done = event.response
        items = [i.model_dump(exclude_none=True) for i in done.output or []]
        reply.extra = {"output_items": items}
        reply.text = "".join(
            part.get("text", "")
            for item in items
            if item.get("type") == "message"
            for part in item.get("content") or []
            if part.get("type") == "output_text"
        )
        for item in items:
          if item.get("type") == "function_call":
            reply.calls[len(reply.calls)] = {
                "id": item.get("call_id") or "",
                "name": item.get("name") or "",
                "arguments": item.get("arguments") or "",
                "extra": {},
                "function_extra": {},
            }
        reply.usage = chat_usage(done.usage)
        reason = getattr(done.incomplete_details, "reason", None)
        if kind == "response.completed":
          reply.finish = "tool_calls" if reply.calls else "stop"
        else:
          reply.finish = reason if reason == "content_filter" else "length"

  async def record(self, reply: Reply) -> None:
    """Updates `prompt_tokens` from `reply` and reports token usage.

    Args:
      reply: Completed `Reply` from `stream()`.
    """
    if reply.usage is None:
      self.prompt_tokens = self.estimate_prompt_tokens()
      return
    self.prompt_tokens = getattr(reply.usage, "prompt_tokens", None) or 0
    await self.report(reply)

  async def report(self, reply: Reply) -> None:
    """Reports token usage from `reply` to the evaluator session if present.

    Args:
      reply: Completed `Reply` whose `usage` should be reported.
    """
    usage = reply.usage
    if usage is None:
      return
    cached = (
        getattr(
            getattr(usage, "prompt_tokens_details", None), "cached_tokens", None
        )
        or 0
    )
    reasoning = (
        getattr(
            getattr(usage, "completion_tokens_details", None),
            "reasoning_tokens",
            None,
        )
        or 0
    )
    prompt = getattr(usage, "prompt_tokens", None) or 0
    completion = getattr(usage, "completion_tokens", None) or 0
    if reasoning:
      await self.session.log(
          f"usage: prompt={prompt} completion={completion} cached={cached}"
          f" reasoning={reasoning}"
      )
    await self.session.usage(MODEL, prompt, completion, cached)

  async def run_tool(self, name: str, args: dict[str, Any]) -> str:
    """Dispatches a tool call by `name` and returns its clipped/spilled output.

    Args:
      name: Tool function name (`bash`, `read_file`, `write_file`, `edit_file`,
        `mcp_search`, `mcp_describe`, `mcp_find`, `mcp_call`, or a direct MCP
        tool name).
      args: Parsed tool arguments dictionary.

    Returns:
      The tool output or error string.
    """
    await self.session.log(f"{name} {json.dumps(args)[:400]}")
    try:
      if name == "mcp_call":
        name, args = str(args.get("tool", "")), args.get("arguments") or {}
        args = json.loads(args) if isinstance(args, str) else args
        if name not in self.mcp:
          return f"error: no tool named {name!r}; use mcp_search/mcp_find"
      if name in self.mcp:
        server, t = self.mcp[name]
        return await self.format_tool_result(
            await server.call(t["name"], args), name
        )
      if name == "mcp_search":
        return self.search_mcp(
            query=str(args.get("query", "")),
            server=str(args.get("server", "")),
            offset=int(args.get("offset", 0) or 0),
            limit=int(args.get("limit", 15) or 15),
        )
      if name == "mcp_describe":
        return self.describe_mcp(args.get("names"))
      if name == "mcp_find":
        return self.find_mcp(str(args.get("query", "")))
      handler = {
          "bash": self.bash,
          "read_file": self.read_file,
          "write_file": self.write_file,
          "edit_file": self.edit_file,
      }.get(name)
      return (
          await self.format_tool_result(await handler(**args), name)
          if handler
          else f"error: there is no tool named {name}"
      )
    except taskbridge.TaskError as exc:
      return f"error: {exc}"
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
    ) as exc:
      return f"error: {type(exc).__name__}: {exc}"

  def path(self, path: str) -> str:
    """Resolves `path` relative to `self.session.workdir` if not absolute.

    Args:
      path: Absolute or workdir-relative file path.

    Returns:
      The resolved container path string.
    """
    return (
        path
        if path.startswith("/")
        else posixpath.join(self.session.workdir, path)
    )

  async def bash(self, command: str, timeout_sec: int = 120) -> str:
    """Executes `command` with bash in the task container.

    Args:
      command: Shell command string to run.
      timeout_sec: Timeout in seconds, cut to end before the time kept for the
        final summary.

    Returns:
      Formatted exit code and command output string.
    """
    cap = int(self.session.limits.get("exec_timeout_sec") or 600)
    left = self.session.time_left()
    if left is not None:
      cap = min(cap, max(1, int(left - self.finish_margin)))
    result = await self.session.exec(
        command, taskbridge.positive_int(timeout_sec, 120, cap)
    )
    code = result.get("exit_code")
    timed_out = bool(result.get("timed_out"))
    note = " (timed out)" if timed_out else ""
    out = result.get("output") or "(no output)"
    self.last_exec_failed = bool(timed_out or (code is not None and code != 0))
    if self.last_exec_failed:
      self.last_exec_snippet = f"exit={code}{note} | {out.strip()[:240]}"
    else:
      self.last_exec_snippet = ""
    return f"exit code {code}{note}\n{out}"

  async def read_file(self, path: str) -> str:
    """Reads a UTF-8 text file from `path`, guarding binary and CAD/BIM files.

    Args:
      path: File path inside the task container.

    Returns:
      Decoded file contents, or compact metadata + parser hint if binary/CAD.
    """
    data = await self.session.read_file(self.path(path))
    if self.enable_doc_tools:
      hint = format_binary_hint(path, data, doc_tools_enabled=self.doc_tools_staged)
      if hint is not None:
        return hint
    elif b"\0" in data[:8192]:
      return (
          f"{path} is a binary file ({len(data)} bytes); inspect it with bash"
          " (python3, unzip -l, ...)"
      )
    return data.decode("utf-8", "replace") or "(empty file)"

  async def write_file(
      self, path: str, content: str, append: bool = False
  ) -> str:
    """Writes or appends `content` to `path` in the task container.

    Runs `ast.parse` on full `.py` writes when `ENABLE_DOC_TOOLS=1` to catch
    syntax errors and stray trailing heredoc markers before execution.

    Args:
      path: Destination file path inside the task container.
      content: Text content to write.
      append: Whether to append to the file instead of overwriting.

    Returns:
      Confirmation string with the resulting file size in bytes (and any
      syntax-check warning for Python files).
    """
    size = await self.session.write_file(
        self.path(path), content, append=bool(append)
    )
    msg = f"{path} now holds {size} bytes"
    if (
        self.enable_doc_tools
        and not append
        and posixpath.splitext(path)[1].lower() == ".py"
    ):
      try:
        ast.parse(content, filename=path)
      except SyntaxError as exc:
        last_line = ""
        for ln in reversed(content.splitlines()):
          if ln.strip():
            last_line = ln.strip()
            break
        extra = (
            f" (note: final line {last_line!r} looks like a stray heredoc terminator)"
            if last_line in HEREDOC_MARKERS
            else ""
        )
        msg += (
            f"\n[SYNTAX ERROR — fix before running: line {exc.lineno}:"
            f" {exc.msg}{extra}]"
        )
    return msg

  async def edit_file(
      self, path: str, old_text: str, new_text: str, replace_all: bool = False
  ) -> str:
    """Replaces `old_text` with `new_text` in `path` inside the task container.

    Args:
      path: Target file path inside the task container.
      old_text: Substring to search for.
      new_text: Replacement string.
      replace_all: Whether to replace all occurrences instead of requiring one.

    Returns:
      Confirmation string or an error message if `old_text` is missing or
      ambiguous.
    """
    text = (await self.session.read_file(self.path(path))).decode("utf-8")
    count = text.count(old_text) if old_text else 0
    if count == 0:
      return f"error: old_text was not found in {path}"
    if count > 1 and not replace_all:
      return (
          f"error: old_text occurs {count} times in {path}; add context to make"
          " it unique, or set replace_all"
      )
    await self.session.write_file(
        self.path(path),
        text.replace(old_text, new_text, -1 if replace_all else 1),
    )
    return f"replaced {count if replace_all else 1} occurrence(s) in {path}"

  def unread(self) -> list[dict[str, Any]]:
    """Returns tool result messages appended after the last assistant turn.

    Returns:
      List of unread `"tool"` role message dictionaries.
    """
    last = max(
        (n for n, m in enumerate(self.messages) if m["role"] == "assistant"),
        default=0,
    )
    return [m for m in self.messages[last:] if m["role"] == "tool"]

  async def compact(self, force: bool = False) -> bool:
    """Compacts conversation history without modifying unread tool results.

    First truncates older read tool outputs (keeping `KEEP_RECENT_RESULTS`
    unless `force` is `True`). If that is insufficient, summarizes older turns
    via a model call. Claude's thinking blocks stay on the kept turns: a block's
    signature does not depend on the turns before it, and Claude refuses a tool
    loop whose newest turn lost its block.

    Args:
      force: Whether compaction was triggered by a context-full error.

    Returns:
      `True` if any tool results were truncated or turns were summarized.
    """
    unread = {id(m) for m in self.unread()}
    results = [
        (n, m) for n, m in enumerate(self.messages) if m["role"] == "tool"
    ]
    # with `force`, the endpoint's own count of the prompt wins when it is
    # larger: the estimate can run low
    cuts, size = [], max(
        self.estimate_prompt_tokens(), self.prompt_tokens if force else 0
    )
    for n, m in results if force else results[:-KEEP_RECENT_RESULTS]:
      if force and self.context_window and size <= self.compact_at():
        break
      if len(m["content"]) > 600 and id(m) not in unread:
        size -= (len(m["content"]) - 400) // 4
        m["content"] = (
            m["content"][:400]
            + "\n[... removed to save context; run the tool again if needed"
            " ...]"
        )
        cuts.append(n)
    if cuts:
      await self.session.log(f"context: cut {len(cuts)} old tool results")
      self.prompt_tokens = self.estimate_prompt_tokens()
      if (
          not force
          or not self.context_window
          or self.prompt_tokens <= self.compact_at()
      ):
        return True
    cut = len(self.messages) - 6
    # the kept turns must not start with tool results whose call was replaced by
    # the notes
    while cut > 3 and self.messages[cut]["role"] == "tool":
      cut -= 1
    if cut < 10:  # too few turns to be worth a notes call
      return bool(cuts)
    try:
      notes = await self.stream(
          self.messages[:cut] + [{"role": "user", "content": SUMMARY_PROMPT}],
          "none",
          self.finish_margin,
      )
    except (openai.APIError, StreamCut, asyncio.TimeoutError) as exc:
      await self.session.log(
          f"context: notes failed ({str(exc)[:200] or 'out of time'})"
      )
      return bool(cuts)
    await self.report(notes)
    if notes.finish is None:
      await self.session.log(
          "context: the notes were cut short, so the turns are kept"
      )
      return bool(cuts)
    text = visible(notes.text)
    if not text:
      await self.session.log(
          "context: the notes came back empty, so the turns are kept"
      )
      return bool(cuts)
    if notes.finish == "length":
      text += "\n[the notes were cut off at the output limit]"
    self.messages = (
        self.messages[:2]
        + [{
            "role": "user",
            "content": (
                "Your notes on the work so far (earlier "
                "turns were removed to save context):\n"
                + text
            ),
        }]
        + self.messages[cut:]
    )
    await self.session.log(f"context: replaced {cut - 2} messages with notes")
    self.prompt_tokens = self.estimate_prompt_tokens()
    return True

  def cut_unread(self) -> bool:
    """Truncates unread tool results as a last resort when context is full.

    Clips each unread tool output exceeding `2 * UNREAD_KEEP` to an equal share
    of the remaining context window (or halves it when the window size is
    unknown).

    Returns:
      `True` if at least one unread tool result was shortened, else `False`.
    """
    unread = [m for m in self.unread() if len(m["content"]) > 2 * UNREAD_KEEP]
    if not unread:
      return False
    share = None
    if self.context_window:
      rest = (
          self.estimate_prompt_tokens()
          - sum(len(m["content"]) for m in unread) // 4
      )
      share = (self.compact_at() - rest) * 4 // len(unread)
    for m in unread:
      size = len(m["content"])
      # a share within 100 characters of the size would barely shrink it
      keep = size // 2 if share is None or share >= size - 100 else share
      m["content"] = clip(m["content"], max(UNREAD_KEEP, keep))
    self.prompt_tokens = self.estimate_prompt_tokens()
    return True


async def solve(session: taskbridge.Session) -> str:
  """Runs `Agent` on `session` and returns the final answer.

  Args:
    session: Active task session.

  Returns:
    The final summary string returned by the agent.
  """
  print(
      f"task: workdir {session.workdir}, model {MODEL},"
      f" {len(session.mcp_servers)} MCP server(s)",
      file=sys.stderr,
  )
  return await Agent(session).run()


if __name__ == "__main__":
  taskbridge.run(solve)
