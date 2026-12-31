# Baseline `v0` Failure Analysis (`24 / 24` Runnable Dev Tasks Measured)

> **Coverage:** All **24 runnable dev tasks** are now measured across three completed GitHub Actions runs on `v0` (`52794269570` Batch 1: 8 tasks; `52904962410` recovery batches: 13 tasks; `52958255921` judge-retry batch: 3 tasks), using `openai-compatible/nvidia/nemotron-3-ultra-550b-a55b` on free NVIDIA NIM (`NIM_MAX_RPM=10`, `MAX_OUTPUT_TOKENS=32768`, `COMPACT_AT_TOKENS=150000`, dataset revision `a10b6d1b56534e2b029615b9df903e13d0a20ad7`). Raw run outputs live in `/tmp/ple-v0/` (outside git). The remaining **5** tasks are known broken upstream Docker builds (`#5` / `#14`) and are transparently separated below (`NA` in [experiments.csv](experiments.csv)).

## 1. Overall Score & Cost Summary

| Subset | Tasks | Mean Score | Projected H2 Cost | Notes |
|---|---|---|---|---|
| **Runnable dev tasks (excluding `#5`/`#14`)** | **24 / 24** (`status=ok`) | **`0.141223`** | **`$53.9050` total** (`$2.2460` / task) | Exact logged scores & tokens in [experiments.csv](experiments.csv) |
| **All 29 dev tasks (5 broken counted as `0.0`)** | **29 / 29** | **`0.116874`** | `$53.9050` measured (`NA` for 5 broken) | Broken Solar tasks: `solar-supplemental-review`, `solar-witness-test-package`, `pre-application-capacity-response`, `permission-to-operate-memo`, `backfeed-energization-reply` |

- **Projected Gemini 4 Hydrogen pricing (Dec 2026):** `$1.50 / 1M` fresh input (`input - cached`), `$0.075 / 1M` cached input read, `$7.50 / 1M` output+reasoning. Actual NIM dev spend was **`$0.00`**. `reasoning_tokens` is `NA` because ATIF-v1.7 `final_metrics` does not separate reasoning tokens from `total_completion_tokens`.
- **By Grader Type (24 runnable):** `rubric` (`n=9`) mean **`0.252624`** (graded by NIM fallback judge), `checks` (`n=12`) mean **`0.081895`**, `checks-judge` (`n=3`) mean **`0.044329`**.
- **Top 5 Costliest Tasks (projected H2):** `heat-rejection-life-cycle-cost` (`$9.1203`, 5,777s), `lv-cable-sizing` (`$5.6115`, 2,928s), `data-center-site-model` (`$5.1464`, 1,967s), `data-hall-mep-routing` (`$5.0008`, 1,445s), `division-26-specifications` (`$3.6991`, 1,475s).

## 2. Discipline Breakdown

| Discipline | Total Dev | Runnable | Broken (`#5`/`#14`) | Runnable Mean | All-Tasks Mean (broken = `0.0`) | Task Scores |
|---|---|---|---|---|---|---|
| **Civil** | 9 | 9 | 0 | **`0.206977`** | **`0.206977`** | `emergency-spillway-check` (0.595), `engineers-estimate-check` (0.304), `footing-settlement-verification` (0.290), `frame-extension-method` (0.282), `shoring-design-verification` (0.221), `fill-compaction-acceptance` (0.093), `landscape-sheet-revision` (0.078), `data-center-site-model` (0.000), `foundation-strategy` (0.000) |
| **Mechanical** | 7 | 7 | 0 | **`0.151823`** | **`0.151823`** | `fire-test-validation-memo` (0.284), `heat-rejection-life-cycle-cost` (0.229), `les-mesh-resolution` (0.207), `fire-solve-convergence` (0.202), `cooling-water-flush-plan` (0.142), `data-hall-mep-routing` (0.000), `data-hall-mep-routing-offset` (0.000) |
| **Electrical** | 9 | 4 | 5 | **`0.078051`** | **`0.034690`** | `lv-cable-sizing` (0.133), `data-hall-device-takeoff` (0.122), `division-26-specifications` (0.057), `mv-conveyance-study` (0.000), + 5 broken Solar tasks |
| **Structural** | 4 | 4 | 0 | **`0.037897`** | **`0.037897`** | `roof-deck-design` (0.098), `wind-diaphragm-shear` (0.054), `eor-review-corrections` (0.000), `seismic-diaphragm-shear` (0.000) |
| **Total** | **29** | **24** | **5** | **`0.141223`** | **`0.116874`** | **7** zero-score runnable tasks; **17** partial-credit tasks |

## 3. Failure-Mode Taxonomy Across All 29 Tasks

| Code | Failure Mode | Tasks Hit | Concrete `v0` Evidence |
|---|---|---|---|
| **(a)** | Upstream Docker/image build failure | **5 / 29** | The 5 `nextcloud_browser` / OpenProject Solar tasks fail image build (`#14` Collabora `301→500`) and service startup (`#5` PG13/17). All 24 other images built & ran cleanly (including `#36` tasks `engineers-estimate-check` and `footing-settlement-verification` on `ubuntu-latest` x86_64). |
| **(b)** | Missed file / drawing sheet or binary `read_file` | **21 / 24** runnable | **21 / 24** tasks ran clipped `find ... \| head` commands (`clip=1–2`) OR called `read_file` directly on binary `.pdf`/`.docx` files (**9 / 24** tasks: e.g., `eor-review-corrections` ×6, `seismic-diaphragm-shear` ×5, `fire-solve-convergence` ×3), receiving raw `PK\x03\x04` / `%PDF-1.4` bytes. |
| **(c)** | PDF / small-font table misread | **Not isolated** | `nemotron-3-ultra-550b-a55b` is text-only (no native vision); `read_file` failed on PDFs before scripts switched to `pdfplumber`/`pymupdf`. |
| **(d)** | Wrong code clause / spec priority / hard-gate violation | **5+ / 24** runnable | **7** runnable tasks scored `0.000`: `data-center-site-model` (zero open upstream bugs — failed hard site/cost/noise gates), `mv-conveyance-study` (`0.000`), `foundation-strategy` (`0.000`), plus upstream-disputed tasks `data-hall-mep-routing` (`#10`/`#59`), `data-hall-mep-routing-offset` (`#10`/`#59`), `eor-review-corrections` (`#6`/`#53`), `seismic-diaphragm-shear` (`#18`/`#29`/`#49`/`#51`). |
| **(e)** | Unit conversion error | **Not isolated** | Requires line-by-line audit of `mv-conveyance-study` and `data-hall-device-takeoff` against project drawings in `v1`. |
| **(f)** | Deliverable format / spreadsheet formula error | **8 / 9** `.xlsx` tasks | **8 of 9** tasks producing `.xlsx` deliverables had **0 formula cells**: `foundation-strategy`, `division-26-specifications`, `seismic-diaphragm-shear`, `lv-cable-sizing`, `roof-deck-design`, `wind-diaphragm-shear`, `eor-review-corrections`, `heat-rejection-life-cycle-cost` (3 workbooks, all 0 formulas). Only `mv-conveyance-study` (`conveyance_study.xlsx:383`) wrote live formulas. |
| **(g)** | Premature `done` / false-confidence verification | **7 / 24** (`0.000` tasks) | In **all 7** `0.000` runnable tasks, the agent's own final summary claimed success (`All deliverables are complete and all gates pass`, `Validation passed!`, `All validation checks passed!`) despite failing the real task constraints. |
| **(h)** | Context bloat / `<stdin>` heredoc & offline-env thrashing | **20 / 24** runnable | **9 / 24** tasks hit offline/missing-pkg errors (`apt-get` / `pip SSLError` / missing `pandas` / `pytesseract`); **10 / 24** hit `<stdin>` heredoc syntax/runtime crashes (`heat-rejection-life-cycle-cost` ×8, `cooling-water-flush-plan` ×5, `seismic-diaphragm-shear` ×5, `mv-conveyance-study` ×5); **6** tasks exceeded 100 steps (`data-hall-mep-routing-offset` 214 steps, `lv-cable-sizing` 182, `heat-rejection-life-cycle-cost` 145, `foundation-strategy` 130, `frame-extension-method` 113). |
| **(i)** | HTTP 400 / 429 / stream drop / MCP overflow | **0 / 24** harness calls | Zero harness HTTP `400`/`429`/stream-drop failures across all 24 runs (`RPMPacer` + `Retry-After` held). Even the **144-tool MCP** task `engineers-estimate-check` (`#7`) succeeded cleanly via `mcp_find` / `mcp_call` (`0.304348`, 30 steps, 0 errors!). *(A transient verifier-container DNS blip hit 3 `custom-3` judge calls in `52904962410`, resolved cleanly on retry in `52958255921`.)* |

## 4. `v1` Engineering Reasoning Case Study Pick

**Selected task:** **`data-center-site-model`** (Civil engineering, `checks`-only, **zero open upstream issues**).
- `v0` scored **`0.000000`** in 34 steps (`$5.1464` proj. H2 cost, 1,967s), outputting an 11.3 KB `model.ifc` and claiming `Submission ready` despite failing hard numeric/spatial gates.
- Purely deterministic programmatic checks, multi-constraint optimization (setbacks, wetlands, noise dB, generator separation, fire access, Phase 1 & total cost caps, stormwater, IFC4), ideal for `v0 → v1` trajectory comparison.

## 5. Top 4 Discipline-Agnostic Phase 3 Harness Changes (Grounded in `v0`)

1. **Binary-safe `read_file` + upfront offline Python environment probe** *(fixes `(b)` & `(h)` — eliminates 9 tasks' raw binary dumps and 9 tasks' offline `pip`/`apt-get`/missing-package errors)*:
   - When `read_file` targets `.pdf`, `.docx`, `.xlsx`, `.dxf`, `.ifc`, or `.zip`, return a compact structured preview/metadata summary (instead of raw `PK\x03\x04` / `%PDF-1.4` bytes) and remind the agent which parser to use.
   - Probe installed Python packages once at session start and state explicitly that the task container has **no internet** (never run `pip install` or `apt-get`).
2. **Full unclipped workspace manifest at turn 0** *(fixes `(b)` — hit 21 / 24 tasks)*:
   - Inject the complete recursive project file listing (grouped by directory with file sizes and `SUPERSEDED`/`archive`/`preliminary` flags) into the initial context so the agent never runs clipped `find | head` commands or misses governing revisions.
3. **Script-first `.py` syntax guard + live Excel formula policy** *(fixes `(f)` & `(h)` — targets 8/9 zero-formula workbooks and 10 tasks' `<stdin>` crashes)*:
   - Validate `.py` files with `ast.parse` inside `write_file` (stripping/catching stray heredoc terminators) and steer the agent to write modular `.py` files instead of giant `<stdin>` heredocs (`heat-rejection-life-cycle-cost` had 8 `<stdin>` crashes / 5,777s / `$9.12`).
   - Require live Excel formulas (`=...`) for all calculated `.xlsx` cells plus an automated formula/error check (`#REF!`, `#DIV/0!`, `#VALUE!`, `#NAME?`).
4. **Independent hard-gate verification & fix pass before `done`** *(fixes `(g)` & `(d)` — targets all 7 `0.000` false-confidence finishes)*:
   - Block premature `done` when the last `exec` failed or any deliverable requirement / numeric constraint / file-format check is unverified; run a fresh-context verification check against `task.md` requirements before emitting `final_message`.
