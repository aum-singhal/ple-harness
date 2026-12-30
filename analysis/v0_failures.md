# Baseline `v0` Failure Analysis

> **Scope note:** No `full-29` GitHub Actions run exists yet. This analysis covers the latest completed evaluation run, **`52776652016`** (the 4-task `v0` calibration batch, 1 `checks`-only task per discipline, run on commit `e655f814d5c20629ab08bc9c34cca71df49273de`, dataset revision `a10b6d1b56534e2b029615b9df903e13d0a20ad7`, model `openai-compatible/nvidia/nemotron-3-ultra-550b-a55b` on free NVIDIA NIM). Raw outputs were downloaded to `/tmp/ple-v0` (outside git). The remaining **25 of 29** dev tasks have not yet been evaluated (`NA` — no scores invented).

## 1. Overall Score & Cost Summary

| Subset | Tasks Evaluated | Mean Score | Projected Hydrogen Cost | Notes |
|---|---|---|---|---|
| **Measured `v0` calibration batch** | **4 / 4** (`complete: true`, `unmeasured: []`) | **`0.092063`** | **`$12.8458` total** (`$3.2115` / task) | Exact logged scores & token counts in [experiments.csv](experiments.csv) |
| **All 29 dev tasks** | 4 / 29 (25 not yet run) | `NA` | `NA` (naive linear est. `~$93.13`) | Pending `full-29` run |
| **Excluding known broken upstream images** (5 Solar tasks `#5`/`#14`) | 4 / 24 (20 not yet run) | `NA` | `NA` (naive linear est. `~$77.08`) | Excluded IDs: `backfeed-energization-reply`, `permission-to-operate-memo`, `pre-application-capacity-response`, `solar-supplemental-review`, `solar-witness-test-package` |

**Cost projection basis (Dec 2026 Gemini 4 Hydrogen rates):** `$1.50 / 1M` fresh input (`input - cached`), `$0.075 / 1M` cached input read, `$7.50 / 1M` output+reasoning. Actual dev-run spend on NVIDIA NIM was **`$0.00`**. `reasoning_tokens` is recorded as `NA` because ATIF-v1.7 `final_metrics` does not separate reasoning tokens from `total_completion_tokens`.

**Prefix caching & infrastructure health:** All 4 runs achieved strong prefix cache hit rates (**69.7%–90.5%**):

| Task | Score | Steps | Runtime | Input (Fresh / Cached) | Cache Hit | Output | Est. H2 Cost |
|---|---|---|---|---|---|---|---|
| `roof-deck-design` | **`0.190476`** | 48 | 849s (14.2m) | 3,891,726 (1,180,302 / 2,711,424) | 69.7% | 138,380 | `$3.0117` |
| `cooling-water-flush-plan` | **`0.177778`** | 102 | 1,207s (20.1m) | 6,966,137 (938,297 / 6,027,840) | 86.5% | 143,349 | `$2.9347` |
| `data-center-site-model` | **`0.000000`** | 43 | 1,251s (20.9m) | 3,665,928 (565,896 / 3,100,032) | 84.6% | 223,378 | `$2.7567` |
| `division-26-specifications` | **`0.000000`** | 136 | 1,263s (21.1m) | 13,918,332 (1,323,900 / 12,594,432) | 90.5% | 161,655 | `$4.1428` |

*(Note: In run `52776652016`, only the old `merge-and-check` step failed due to `actions/download-artifact@v8` extracting a single artifact flat; fixed in commit `c25e054`.)*

## 2. Discipline Breakdown

| Discipline | Total Dev Tasks | Evaluated in `v0` | Evaluated Mean Score | Unrun Tasks | Known Upstream Blockers |
|---|---|---|---|---|---|
| **Structural** | 4 | 1 (`roof-deck-design`) | **`0.190476`** | 3 | `#4`/`#47`/`#54` (`wind-diaphragm-shear`), `#18`/`#29`/`#49`/`#51` (`seismic-diaphragm-shear`), `#6`/`#53` (`eor-review-corrections`); minor `#40`/`#41`/`#45`/`#48` on `roof-deck-design` |
| **Civil** | 9 | 1 (`data-center-site-model`) | **`0.000000`** | 8 | `#7` (144-tool MCP) + `#36` (`engineers-estimate-check`, `footing-settlement-verification`); `#39`/`#56` (`frame-extension-method`) |
| **Electrical** | 9 | 1 (`division-26-specifications`) | **`0.000000`** | 8 | `#5` + `#14` (5 broken Solar/OpenProject/Collabora images); `#57` (`lv-cable-sizing`); minor `#38`/`#52` on `division-26-specifications` |
| **Mechanical** | 7 | 1 (`cooling-water-flush-plan`) | **`0.177778`** | 6 | `#10`/`#59` (`data-hall-mep-routing` / `-offset`); `#25`/`#37`/`#46` (`heat-rejection-life-cycle-cost`) |
| **Total** | **29** | **4** | **`0.092063`** (4-task) | **25** | 5 broken build images (`#5`/`#14`), 4 NumPy 1.26.4/Py3.13 build risks (`#36`) |

## 3. Failure-Mode Taxonomy (Observed Evidence Across `v0`)

| Code | Failure Mode | Observed Count (`v0` 4 tasks) | Concrete Trajectory Evidence |
|---|---|---|---|
| **(a)** | Upstream Docker/image build failure | **0 / 4** (5 known unrun) | All 4 calibration images built & ran cleanly. Known unrun blockers: 5 Solar tasks (`#5` PG13/17 + `#14` Collabora 301→500) and `#36` build risk. |
| **(b)** | Missed file / drawing sheet (or unreadable binary doc read) | **3 / 4** | All 3 `final_batch4` tasks clipped discovery with `find ... \| head -20`/`-50`/`-100` (e.g., `roof-deck-design` step 4, `division-26-specifications` steps 2 & 5, `cooling-water-flush-plan` step 4) AND called `read_file` directly on binary `.docx`/`.pdf` files (`division-26-specifications` step 6, `roof-deck-design` step 5, `cooling-water-flush-plan` step 5), receiving raw `PK\x03\x04` / `%PDF-1.4` bytes. |
| **(c)** | PDF / small-font table misread | **Not directly isolable** | Text-only model; binary `read_file` failed on PDFs before switching to `pdfplumber`/`pymupdf` (with `fitz` deprecation warnings in `division-26-specifications`). No OCR available (`pytesseract` missing in `cooling-water-flush-plan` step 15). |
| **(d)** | Wrong code clause / spec priority / hard constraint violation | **1 / 4 confirmed** (+ upstream disputes) | `data-center-site-model` step 34 violated **3 hard gates**: `R2: 48.01 dB VIOLATION`, `Phase 1 Cost: 331.5 (cap 314)`, `Total Cost: 600.8 (cap 473)`. Minor upstream rubric/spec disputes exist on `roof-deck-design` (`#40`, `#41`, `#45`, `#48`) and `division-26-specifications` (`#38`, `#52`). |
| **(e)** | Unit conversion error | **0 confirmed** | Not observed directly from trajectories; requires checking individual numeric assertions against engineering docs during `v1` case study. |
| **(f)** | Deliverable format / spreadsheet formula error | **2 / 4 confirmed** | `roof-deck-design`: `deck_design.xlsx` (6 sheets) and `constraint_register.xlsx` (1 sheet) both have **0 formula cells**. `division-26-specifications`: `design_basis.xlsx` (7 sheets) has **0 formula cells**. All values are hardcoded static numbers. |
| **(g)** | Premature `done` / incomplete artifact | **1 / 4 severe** | `data-center-site-model` finished at step 43 with a 91-char `final_message.md` and 14 KB `model.ifc` even though both `final_fix.py` (step 34) and `generate_final_ifc.py` (step 35) crashed with `NameError: name 'EOF' is not defined` (stray bash heredoc terminator pasted into Python via `write_file`) and its own checker exited `1` with 3 active hard-gate violations. |
| **(h)** | Context bloat / repetition loop / inline-script & env thrashing | **2 / 4 severe** | `division-26-specifications`: **136 steps / 132 `exec` calls / 13.92M input tokens** (3.6× `roof-deck-design`), with 4 `<stdin>` inline-script crashes (`re.error`, `UnicodeDecodeError`, `IndexError`, `docx`). `cooling-water-flush-plan`: **102 steps / 9 non-zero exits**, including running `apt-get` (`exit_code=100`, step 16) and `pip install` (`SSLError`, step 58) inside an offline container and importing missing `pandas` twice (steps 30, 96). |
| **(i)** | HTTP 400 / 429 / stream drop / MCP overflow | **0 / 4** | Zero HTTP 400s, zero unhandled HTTP 429s, zero stream drops, zero `OutOfTime`/`CutOff`, zero compaction triggers (`compact_hints=0`), zero MCP overflows across 76 minutes of execution. `RPMPacer` (`NIM_MAX_RPM=10`), `Retry-After`, and `chat_template_kwargs` held rock-solid. |

### Per-Task Failure Tags
- **`roof-deck-design` (`0.190476`):** `f, b` — 48 steps, 0 xlsx formula cells, binary `read_file` on `.pdf`, clipped `find | head -50`, 4 truncated outputs, 1 script crash (`step 30`), minor upstream issues `#40/#41/#45/#48`.
- **`data-center-site-model` (`0.000000`):** `g, d` — 43 steps, premature `done` after 3 failed hard gates (`R2 48.01 dB`, P1 cost `331.5>314`, total cost `600.8>473`) + stray heredoc `EOF` `NameError` crashes (`steps 34–35`), 12 non-zero exits.
- **`division-26-specifications` (`0.000000`):** `f, h, b` — 136 steps / 13.92M input tokens, 0 xlsx formula cells, binary `read_file` on `.docx`, clipped `find | head -20/-100`, 4 `<stdin>` script errors, minor upstream issues `#38/#52`.
- **`cooling-water-flush-plan` (`0.177778`):** `h, b` — 102 steps, 9 non-zero exits (`pytesseract`, offline `apt-get`, offline `pip SSLError`, `pandas` ×2), binary `read_file` on `.docx`, clipped `find | head -100`. No open grader-bug issues.

## 4. `v1` Engineering Reasoning Case Study Pick

**Selected task:** **`data-center-site-model`** (Civil engineering, `checks`-only, **zero open upstream issues**).

Why this is the strongest Stage 1 Writeup case study:
- Clear quantitative multi-constraint optimization loop (wetland buffers, setbacks, 28 m generator separation, 18 m fire access, acoustic R1/R2 dB limits, visual screening, Phase 1 cost cap `314`, total cost cap `473`, stormwater retention, IFC4 schema validity).
- Dramatic, cleanly measurable `v0` failure: scored **`0.000`** despite building 9 valid footprints, solely because it stopped early with 3 small hard-gate violations (`R2: 48.01 dB`, Phase 1 cost `331.5 vs 314`, Total cost `600.8 vs 473`) and a stray `EOF` syntax crash in both final scripts.
- Purely deterministic programmatic grading — zero LLM-judge noise when measuring `v0 → v1` improvement.

## 5. Top 4 Discipline-Agnostic Phase 3 Harness Changes (Grounded in `v0`)

1. **Binary-safe `read_file` + upfront offline environment probe** *(fixes `(b)` & `(h)` — hit 3/4 tasks, saved ~10 wasted steps on `cooling-water-flush-plan`)*:
   - Detect binary extensions (`.pdf`, `.docx`, `.xlsx`, `.dxf`, `.ifc`, `.zip`) in `read_file` and return a concise structured hint/preview (or extracted text summary for `.pdf`/`.docx`/`.xlsx`) instead of raw `PK\x03\x04` / `%PDF-1.4` bytes.
   - Inject a one-shot list of installed Python packages (and explicit rule: *container has NO internet; never run `apt-get` or `pip install`*) into the initial system context so the agent stops trying `pytesseract`/`pandas`/`apt-get`/`pip`.
2. **Independent hard-gate verification & fix loop before `done`** *(fixes `(g)` & `(d)` — directly targets `data-center-site-model`'s `0.000`)*:
   - Never allow the agent to terminate on a final `exit_code != 0` or after its own checker prints `VIOLATION` / `FAIL` / over-cap metrics.
   - Add a fresh-context verification pass before sending `done` that re-checks every deliverable file exists, re-runs generated scripts/verifiers end-to-end, verifies every stated constraint & cost cap passes with margin, and refuses to finish with a stub summary when failures remain.
3. **Full unclipped workspace manifest at turn 0** *(fixes `(b)` — hit 3/3 `final_batch4` tasks)*:
   - Automatically generate and present a complete project file tree (grouped by folder, showing file sizes and flagging `SUPERSEDED`, `archive`, `preliminary`, and revision markers) so the agent never runs clipped `find | head -20`/`-50`/`-100` commands or misses governing revisions.
4. **Script-first execution with syntax guard + live Excel formula policy** *(fixes `(f)` & `(h)` — cuts `division-26-specifications`'s 136 steps / 13.92M tokens and fixes 0-formula workbooks on 2/2 xlsx tasks)*:
   - Strip accidental trailing shell heredoc markers (`EOF`/`PY`) or run `ast.parse`/`py_compile` immediately inside `write_file` when writing `.py` files (catching `data-center-site-model`'s `NameError: name 'EOF'` in 1 ms).
   - Instruct the agent to build reusable `.py` scripts instead of fragile `python3 -c` / `<stdin>` heredocs, and to populate calculated Excel cells with live Excel formulas (`=...`) followed by a formula-error check (`#REF!`, `#DIV/0!`, `#VALUE!`, `#NAME?`) instead of hardcoded values.
