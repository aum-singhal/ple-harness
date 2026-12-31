"""Unit tests for Phase 3 (v1) modular harness upgrades.

All tests run locally with mocked model/session endpoints ($0 API spend).
Run with:
    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
  sys.path.insert(0, REPO_ROOT)


def _install_stubs() -> None:
  """Installs minimal stubs for openai and websockets when running outside venv."""
  if "openai" not in sys.modules:

    class FakeOpenAIError(Exception):
      pass

    class FakeAPIError(FakeOpenAIError):
      pass

    class FakeAPIStatusError(FakeAPIError):
      def __init__(self, message: str, status_code: int = 400, headers=None):
        super().__init__(message)
        self.status_code = status_code
        self.response = types.SimpleNamespace(headers=headers or {})

    openai_mod = types.ModuleType("openai")
    openai_mod.AsyncOpenAI = lambda **kw: types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace()),
        responses=types.SimpleNamespace(),
    )
    openai_mod.OpenAIError = FakeOpenAIError
    openai_mod.APIError = FakeAPIError
    openai_mod.APIStatusError = FakeAPIStatusError
    sys.modules["openai"] = openai_mod

  if "websockets" not in sys.modules:
    ws_mod = types.ModuleType("websockets")
    ws_asyncio = types.ModuleType("websockets.asyncio")
    ws_server = types.ModuleType("websockets.asyncio.server")
    ws_server.serve = lambda *a, **kw: None
    ws_exc = types.ModuleType("websockets.exceptions")
    ws_exc.ConnectionClosed = Exception
    sys.modules["websockets"] = ws_mod
    sys.modules["websockets.asyncio"] = ws_asyncio
    sys.modules["websockets.asyncio.server"] = ws_server
    sys.modules["websockets.exceptions"] = ws_exc


_install_stubs()

import openai  # noqa: E402
import serve  # noqa: E402
from tools import pdf_crop, pdf_extract, xlsx_audit  # noqa: E402


def _make_minimal_xlsx(
    path: str,
    sheets: dict[str, list[tuple[str, str | None, str | None, str | None]]],
) -> None:
  """Creates a valid minimal .xlsx zip archive using pure stdlib XML.

  Each sheet maps sheet name -> list of (ref, cell_type, formula, value).
  """
  sheet_names = list(sheets.keys())
  with zipfile.ZipFile(path, "w") as zf:
    ct_overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(sheet_names) + 1)
    )
    zf.writestr(
        "[Content_Types].xml",
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        f"{ct_overrides}</Types>",
    )
    zf.writestr(
        "_rels/.rels",
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1"'
        ' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"'
        ' Target="xl/workbook.xml"/></Relationships>',
    )
    wb_sheets = "".join(
        f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>'
        for i, name in enumerate(sheet_names, 1)
    )
    zf.writestr(
        "xl/workbook.xml",
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{wb_sheets}</sheets></workbook>",
    )
    rels = "".join(
        f'<Relationship Id="rId{i}"'
        ' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"'
        f' Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(sheet_names) + 1)
    )
    zf.writestr(
        "xl/_rels/workbook.xml.rels",
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{rels}</Relationships>",
    )
    for i, name in enumerate(sheet_names, 1):
      rows_xml: dict[int, list[str]] = {}
      for ref, ctype, formula, value in sheets[name]:
        row_num = int("".join(ch for ch in ref if ch.isdigit()))
        t_attr = f' t="{ctype}"' if ctype else ""
        inner = ""
        if formula is not None:
          inner += f"<f>{formula}</f>"
        if value is not None:
          inner += f"<v>{value}</v>"
        rows_xml.setdefault(row_num, []).append(
            f'<c r="{ref}"{t_attr}>{inner}</c>'
        )
      body = "".join(
          f'<row r="{rn}">{"".join(cells)}</row>'
          for rn, cells in sorted(rows_xml.items())
      )
      zf.writestr(
          f"xl/worksheets/sheet{i}.xml",
          '<?xml version="1.0" encoding="UTF-8"?>'
          '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
          f"<sheetData>{body}</sheetData></worksheet>",
      )


class FakeSession:
  """Minimal async Session fake executing commands locally inside a temp dir."""

  def __init__(self, workdir: str, instruction: str = "Complete the task.", mcp_servers=None, time_left_val=3600.0):
    self.workdir = workdir
    self.instruction = instruction
    self.mcp_servers = mcp_servers or []
    self.limits = {"exec_timeout_sec": 120}
    self.final_message = ""
    self.logs: list[str] = []
    self.files_written: dict[str, str] = {}
    self.usage_records: list[tuple] = []
    self._time_left = time_left_val

  def time_left(self):
    return self._time_left

  async def log(self, msg: str):
    self.logs.append(msg)

  async def usage(self, model, prompt, completion, cached):
    self.usage_records.append((model, prompt, completion, cached))

  async def write_file(self, path: str, content: str, append: bool = False) -> int:
    self.files_written[path] = content
    # Persist scripts written to /tmp/ple_* or under workdir so local exec works.
    if path.startswith(self.workdir) or path.startswith("/tmp/ple_"):
      os.makedirs(os.path.dirname(path), exist_ok=True)
      mode = "a" if append else "w"
      with open(path, mode, encoding="utf-8") as fh:
        fh.write(content)
      return os.path.getsize(path)
    return len(content.encode("utf-8"))

  async def read_file(self, path: str) -> bytes:
    with open(path, "rb") as fh:
      return fh.read()

  async def exec(self, command: str, timeout_sec: int = 120) -> dict:
    proc = subprocess.run(
        ["bash", "-c", command],
        cwd=self.workdir,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )
    return {
        "exit_code": proc.returncode,
        "output": (proc.stdout or "") + (proc.stderr or ""),
        "timed_out": False,
    }


class FakeMCPServer:
  def __init__(self, name: str, count: int):
    self.name = name
    self.tools = [
        {
            "name": f"op_{i}",
            "description": f"{name} operation {i} for engineering workflow",
            "inputSchema": {
                "type": "object",
                "properties": {"arg": {"type": "string"}},
            },
        }
        for i in range(count)
    ]
    self.called: list[tuple[str, dict]] = []

  async def call(self, name: str, arguments: dict) -> str:
    self.called.append((name, arguments))
    return f"ok:{self.name}:{name}:{arguments.get('arg', '')}"


class TestInventory(unittest.IsolatedAsyncioTestCase):
  async def test_inventory_enabled_and_disabled(self):
    with tempfile.TemporaryDirectory() as td:
      with open(os.path.join(td, "spec.pdf"), "wb") as f:
        f.write(b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n2 0 obj << /Type /Page >> endobj\n")
      with open(os.path.join(td, "data.csv"), "w") as f:
        f.write("load_kW,voltage_kV\n100,13.8\n200,13.8\n")
      with open(os.path.join(td, "SUPERSEDED_rev0.txt"), "w") as f:
        f.write("old")
      with open(os.path.join(td, "model.ifc"), "w") as f:
        f.write("ISO-10303-21;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")
      _make_minimal_xlsx(
          os.path.join(td, "calc.xlsx"),
          {"Inputs": [("A1", "n", None, "10")], "Summary": [("A1", "n", "Inputs!A1*2", "20")]},
      )

      sess = FakeSession(td, "Check all files.")
      with mock.patch.dict(os.environ, {"ENABLE_INVENTORY": "1"}):
        agent = serve.Agent(sess)
        manifest = await agent.build_inventory()
      self.assertIn("Phase 0 Deterministic Workspace Manifest", manifest)
      self.assertIn("spec.pdf", manifest)
      self.assertIn("pages=2", manifest)
      self.assertIn("calc.xlsx", manifest)
      self.assertIn("Inputs", manifest)
      self.assertIn("SUPERSEDED_rev0.txt", manifest)
      self.assertIn("REVISION/ARCHIVE FLAGS", manifest)
      self.assertIn(".ifc=1", manifest)
      self.assertIn("NO INTERNET", manifest)

      with mock.patch.dict(os.environ, {"ENABLE_INVENTORY": "0"}):
        agent_off = serve.Agent(sess)
        self.assertEqual(await agent_off.build_inventory(), "")


class TestDocTools(unittest.IsolatedAsyncioTestCase):
  async def test_stage_and_guards(self):
    with tempfile.TemporaryDirectory() as td:
      sess = FakeSession(td)
      with mock.patch.dict(os.environ, {"ENABLE_DOC_TOOLS": "1"}):
        agent = serve.Agent(sess)
        staged = await agent.stage_doc_tools()
        self.assertEqual(len(staged), 3)
        self.assertTrue(agent.doc_tools_staged)

        # Binary read_file guard on PDF and XLSX
        pdf_path = os.path.join(td, "drawing.pdf")
        with open(pdf_path, "wb") as f:
          f.write(b"%PDF-1.4\n/Type /Page\n")
        out_pdf = await agent.read_file("drawing.pdf")
        self.assertIn("pdf_extract.py", out_pdf)
        self.assertNotIn("%PDF-1.4", out_pdf)

        xlsx_path = os.path.join(td, "calc.xlsx")
        _make_minimal_xlsx(xlsx_path, {"S1": [("A1", "n", "1+1", "2")]})
        out_xlsx = await agent.read_file("calc.xlsx")
        self.assertIn("xlsx_audit.py", out_xlsx)

        # Large IFC guard
        ifc_path = os.path.join(td, "big.ifc")
        with open(ifc_path, "w") as f:
          f.write("ISO-10303-21;\n" + ("#1=IFCWALL();\n" * 2000) + "END-ISO-10303-21;\n")
        out_ifc = await agent.read_file("big.ifc")
        self.assertIn("large CAD/BIM text file", out_ifc)

        # Python ast.parse syntax guard + stray heredoc marker detection
        bad = await agent.write_file("broken.py", "x = (\nEOF\n")
        self.assertIn("SYNTAX ERROR", bad)
        self.assertIn("heredoc", bad)

        good = await agent.write_file("ok.py", "def add(a, b):\n    return a + b\n")
        self.assertNotIn("SYNTAX ERROR", good)

  def test_xlsx_audit_and_pdf_helpers(self):
    with tempfile.TemporaryDirectory() as td:
      bad_xlsx = os.path.join(td, "bad.xlsx")
      _make_minimal_xlsx(
          bad_xlsx,
          {
              "Calc": [
                  ("A1", "n", None, "10"),
                  ("A2", "n", "A1/0", "#DIV/0!"),
                  ("A3", "e", "SUM(#REF!)", "#REF!"),
              ]
          },
      )
      rep_bad = xlsx_audit._audit_stdlib(bad_xlsx, check_empty=False)
      self.assertEqual(rep_bad["total_formulas"], 2)
      self.assertGreaterEqual(rep_bad["total_errors"], 2)

      static_xlsx = os.path.join(td, "static.xlsx")
      _make_minimal_xlsx(static_xlsx, {"Calc": [("A1", "n", None, "42")]})
      rep_static = xlsx_audit._audit_stdlib(static_xlsx, check_empty=False)
      self.assertEqual(rep_static["total_formulas"], 0)
      self.assertTrue(any("ZERO Excel formulas" in w for w in rep_static["warnings"]))

      clean_xlsx = os.path.join(td, "clean.xlsx")
      _make_minimal_xlsx(
          clean_xlsx, {"Calc": [("A1", "n", None, "10"), ("A2", "n", "A1*3", "30")]}
      )
      rep_clean = xlsx_audit._audit_stdlib(clean_xlsx, check_empty=False)
      self.assertEqual(rep_clean["total_formulas"], 1)
      self.assertEqual(rep_clean["total_errors"], 0)

    self.assertEqual(pdf_extract.parse_pages("1-3,5", 10), [0, 1, 2, 4])
    self.assertEqual(pdf_crop.parse_bbox("0.1,0.2,0.8,0.9"), (0.1, 0.2, 0.8, 0.9))
    with self.assertRaises(ValueError):
      pdf_crop.parse_bbox("0.8,0.2,0.1,0.9")


class TestMCPFilter(unittest.IsolatedAsyncioTestCase):
  def _populate_144(self, agent: serve.Agent):
    counts = {
        "calendar": 17,
        "excel": 32,
        "filesystem": 6,
        "mail": 7,
        "pdfs": 5,
        "powerpoint": 38,
        "stirrup": 2,
        "word": 37,
    }
    assert sum(counts.values()) == 144
    for sname, n in counts.items():
      srv = FakeMCPServer(sname, n)
      for t in srv.tools:
        agent.mcp[f"{sname}__{t['name']}"] = (srv, t)

  async def test_144_tool_lazy_filter(self):
    with tempfile.TemporaryDirectory() as td:
      sess = FakeSession(td)
      with mock.patch.dict(os.environ, {"ENABLE_MCP_FILTER": "1", "MCP_FILTER_THRESHOLD": "40"}):
        agent = serve.Agent(sess)
        self._populate_144(agent)
        # Exercise connect_mcp decision logic using stubbed start
        fake_servers = []
        counts = {
            "calendar": 17, "excel": 32, "filesystem": 6, "mail": 7,
            "pdfs": 5, "powerpoint": 38, "stirrup": 2, "word": 37,
        }
        sess.mcp_servers = [{"name": s, "url": f"http://local/{s}"} for s in counts]

        class StubMCPClient:
          def __init__(self, _sess, spec):
            self.name = spec["name"]
            self._inner = FakeMCPServer(self.name, counts[self.name])
            self.tools = self._inner.tools
            fake_servers.append(self)

          async def start(self):
            return None

          async def call(self, name, args):
            return await self._inner.call(name, args)

        agent.mcp.clear()
        with mock.patch.object(serve, "MCPServer", StubMCPClient):
          catalog = await agent.connect_mcp()

        tool_names = [t["function"]["name"] for t in agent.tools]
        self.assertTrue(agent.mcp_filtered)
        self.assertEqual(len(agent.mcp), 144)
        self.assertEqual(
            tool_names,
            ["bash", "read_file", "write_file", "edit_file", "mcp_search", "mcp_describe", "mcp_call"],
        )
        self.assertIn("Total: 144 tools", catalog)
        self.assertIn("powerpoint (38 tools)", catalog)
        self.assertLess(len(catalog), 600)

        # Pagination
        p1 = await agent.run_tool("mcp_search", {"server": "excel", "offset": 0, "limit": 10})
        self.assertIn("Showing 1-10 of 32", p1)
        self.assertIn("next_offset=10", p1)

        # Schema describe + invoke
        desc = await agent.run_tool("mcp_describe", {"names": ["excel__op_3"]})
        self.assertIn("inputSchema" if False else "parameters:", desc)
        self.assertIn("excel__op_3", desc)
        res = await agent.run_tool("mcp_call", {"tool": "excel__op_3", "arguments": {"arg": "hello"}})
        self.assertEqual(res, "ok:excel:op_3:hello")

        # Backward compatibility alias
        found = await agent.run_tool("mcp_find", {"query": "stirrup"})
        self.assertIn("stirrup__op_0", found)

  async def test_small_mcp_exposed_directly(self):
    with tempfile.TemporaryDirectory() as td:
      sess = FakeSession(td)
      sess.mcp_servers = [{"name": "calc", "url": "http://local/calc"}]

      class StubSmall:
        def __init__(self, _sess, spec):
          self.name = spec["name"]
          self._inner = FakeMCPServer(self.name, 5)
          self.tools = self._inner.tools

        async def start(self):
          return None

      with mock.patch.dict(os.environ, {"ENABLE_MCP_FILTER": "1", "MCP_FILTER_THRESHOLD": "40"}):
        agent = serve.Agent(sess)
        with mock.patch.object(serve, "MCPServer", StubSmall):
          prompt = await agent.connect_mcp()
      self.assertFalse(agent.mcp_filtered)
      self.assertEqual(len(agent.tools), 9)
      self.assertIn("Task MCP Tools", prompt)


class TestVerifyGateAndSpill(unittest.IsolatedAsyncioTestCase):
  async def test_verify_gate_blocks_and_respects_max_repair_rounds(self):
    with tempfile.TemporaryDirectory() as td:
      out_path = os.path.join(td, "output", "summary.json")
      sess = FakeSession(td, instruction=f"Write valid JSON deliverable to {out_path}.")

      replies = [
          serve.Reply(),
          serve.Reply(),
          serve.Reply(),
      ]
      for r in replies:
        r.text = "All deliverables complete and verified!"
        r.finish = "stop"

      idx = {"i": 0}

      async def fake_complete(**kw):
        r = replies[min(idx["i"], len(replies) - 1)]
        idx["i"] += 1
        return r

      with mock.patch.dict(os.environ, {"ENABLE_VERIFY_GATE": "1", "MAX_REPAIR_ROUNDS": "2", "ENABLE_INVENTORY": "0", "ENABLE_DOC_TOOLS": "0"}):
        agent = serve.Agent(sess)
        agent.complete = fake_complete
        await agent.run()
      self.assertEqual(agent.repair_round, 2)
      self.assertEqual(idx["i"], 3)

      # With MAX_REPAIR_ROUNDS=0, finishes immediately
      idx["i"] = 0
      with mock.patch.dict(os.environ, {"ENABLE_VERIFY_GATE": "1", "MAX_REPAIR_ROUNDS": "0", "ENABLE_INVENTORY": "0", "ENABLE_DOC_TOOLS": "0"}):
        agent0 = serve.Agent(sess)
        agent0.complete = fake_complete
        await agent0.run()
      self.assertEqual(agent0.repair_round, 0)
      self.assertEqual(idx["i"], 1)

      # With clean deliverable present, passes on first attempt (0 repair rounds)
      os.makedirs(os.path.dirname(out_path), exist_ok=True)
      with open(out_path, "w") as f:
        json.dump({"status": "ok"}, f)
      idx["i"] = 0
      with mock.patch.dict(os.environ, {"ENABLE_VERIFY_GATE": "1", "MAX_REPAIR_ROUNDS": "2", "ENABLE_INVENTORY": "0", "ENABLE_DOC_TOOLS": "0"}):
        agent_ok = serve.Agent(sess)
        agent_ok.complete = fake_complete
        await agent_ok.run()
      self.assertEqual(agent_ok.repair_round, 0)
      self.assertEqual(idx["i"], 1)

  async def test_verify_gate_flags_failed_last_exec_and_bad_json(self):
    with tempfile.TemporaryDirectory() as td:
      out_json = os.path.join(td, "report.json")
      with open(out_json, "w") as f:
        f.write("{not valid json")
      sess = FakeSession(td, instruction=f"Deliver {out_json}.")
      with mock.patch.dict(os.environ, {"ENABLE_VERIFY_GATE": "1", "ENABLE_DOC_TOOLS": "0"}):
        agent = serve.Agent(sess)
        agent.last_exec_failed = True
        agent.last_exec_snippet = "exit=1 | Boom"
        fb = await agent.verify_deliverables()
      self.assertIn("non-zero", fb)
      self.assertIn("INVALID JSON", fb)

  async def test_tool_output_spilling(self):
    with tempfile.TemporaryDirectory() as td:
      sess = FakeSession(td)
      with mock.patch.dict(os.environ, {"TOOL_RESULT_CHARS": "15000"}):
        agent = serve.Agent(sess)
        big = "A" * 12000 + "MIDDLE" + "Z" * 12000
        spilled = await agent.format_tool_result(big, "bash")
      self.assertIn("spilled to /tmp/ple_spill_1_bash.txt", spilled)
      self.assertIn("24006 total chars", spilled)
      self.assertTrue(spilled.startswith("A" * 10000))
      self.assertTrue(spilled.endswith("Z" * 5000))
      self.assertIn("/tmp/ple_spill_1_bash.txt", sess.files_written)


class TestHydrogenGuardrails(unittest.IsolatedAsyncioTestCase):
  def test_hydrogen_profile_strictness(self):
    self.assertEqual(serve.detect_profile("google-cloud/gemini-4-hydrogen", ""), "gemini-hydrogen")
    self.assertEqual(serve.build_effort("gemini-hydrogen", "google-cloud/gemini-4-hydrogen", "minimal"), {"reasoning_effort": "high"})
    self.assertEqual(serve.build_effort("gemini-hydrogen", "google-cloud/gemini-4-hydrogen", "none"), {"reasoning_effort": "high"})
    self.assertEqual(serve.build_effort("gemini-hydrogen", "google-cloud/gemini-4-hydrogen", "max"), {"reasoning_effort": "xhigh"})
    self.assertEqual(serve.build_effort("gemini-hydrogen", "google-cloud/gemini-4-hydrogen", "low"), {"reasoning_effort": "low"})
    self.assertEqual(serve.build_extra_body("gemini-hydrogen"), {})
    msgs = [{"role": "system", "content": [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}]}]
    cleaned = serve.marked(msgs)
    self.assertNotIn("cache_control", cleaned[0]["content"][0])

  async def test_no_blind_retry_on_http_400(self):
    with tempfile.TemporaryDirectory() as td:
      sess = FakeSession(td)
      agent = serve.Agent(sess)
      agent.profile = "gemini-hydrogen"
      agent.pacer = serve.RPMPacer(0)
      calls = {"n": 0}

      async def bad_stream(*a, **kw):
        calls["n"] += 1
        raise openai.APIStatusError("bad request: malformed parameter", status_code=400)

      agent.stream = bad_stream
      with self.assertRaises(openai.APIStatusError):
        await agent.complete()
      self.assertEqual(calls["n"], 1)


if __name__ == "__main__":
  unittest.main()
