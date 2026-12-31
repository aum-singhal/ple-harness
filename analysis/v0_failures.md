# Baseline `v0` Partial Failure Analysis (`n = 8 / 29`)

> **Status: PARTIAL BASELINE (`n = 8 / 29` completed tasks).**
> Covers GitHub Actions `full-29` run **`52794269570`** (commit `722f1f2`, dataset revision `a10b6d1b56534e2b029615b9df903e13d0a20ad7`, model `openai-compatible/nvidia/nemotron-3-ultra-550b-a55b` on free NVIDIA NIM, `NIM_MAX_RPM=10`). Raw outputs from Batch 1 were downloaded to `/tmp/ple-v0/art/` (outside git).

## 1. Run `52794269570` Job Diagnosis

| Job | Status / Conclusion | Duration | Root Cause | Verdict |
|---|---|---|---|---|
| **Prepare Task Batches** | `success` | 5s | Split 29 dev tasks round-robin into 4 batches (`8, 7, 7, 7`). | Complete |
| **Eval batch-1 (8 tasks)** | **`success`** | 302m (5h 02m) | All 8 tasks finished (`complete: true`, `unmeasured: []`); `ple-batch-batch-1` uploaded (1.16 MB). | **Complete** |
| **Eval batch-2 (7 tasks)** | **`failure`** (Attempt 1) | 177m (2h 57m) | Died mid-step (`Run eval/run.py`: `conclusion: null`, `if: always()` upload/cleanup never ran, logs `HTTP 404 BlobNotFound`). Runner VM crashed (OOM/disk exhaustion) while building/running heavy ~17 GB world images, and contains 2 broken Solar tasks (`#5`/`#14`). | **CANCEL re-run** |
| **Eval batch-3 (7 tasks)** | **`failure`** | 124m (2h 04m) | Same runner VM crash mid-step (`conclusion: null`, `if: always()` never ran, logs `BlobNotFound` -> empty mobile log archive). Contains 2 broken Solar tasks (`#5`/`#14`). | **Failed (VM crash)** |
| **Eval batch-4 (7 tasks)** | **`cancelled`** | 335m (5h 35m) | Hit GitHub's **`timeout-minutes: 330`** hard limit before `upload-artifact` could run. Contains slow 144-tool MCP task `engineers-estimate-check` (`#7`/`#36`) + 1 broken Solar task (`#5`/`#14`). | **Timed out** |
| **Merge & Validate Artifacts** | `success` | 8s | Merged Batch 1 (`8 / 29` usable) into `ple-merged-artifacts`. | Partial (`8/29`) |

## 2. Partial Score & Cost Summary (`n = 8 / 29`)

- **Batch 1 Mean Score (`n = 8 / 29`):** **`0.159617`** (actual NIM spend: **`$0.00`**)
- **Projected Gemini 4 Hydrogen Cost (`n = 8`):** **`$20.7410` total** (`$2.5926` / task) at `$1.50/1M` fresh input, `$0.075/1M` cached read, `$7.50/1M` output+reasoning (`reasoning_tokens = NA` in ATIF `final_metrics`).
- **Prefix cache hit rate:** **76.6%–93.3%** across all 8 tasks.

| Task ID | Discipline | Grader | Score | Runtime | Input (Cache Hit) | Output | Est. H2 Cost | Failure Tags |
|---|---|---|---|---|---|---|---|---|
| `emergency-spillway-check` | Civil | `rubric` | **`0.594595`** | 401s | 913,918 (86.5%) | 17,463 | `$0.3754` | `b` |
| `footing-settlement-verification` | Civil | `rubric` | **`0.290323`** | 349s | 1,744,848 (91.1%) | 28,795 | `$0.5678` | `b, h` |
| `fire-solve-convergence` | Mechanical | `rubric` | **`0.201550`** | 314s | 1,335,228 (90.3%) | 28,537 | `$0.4989` | `b, h` |
| `lv-cable-sizing` | Electrical | `checks-judge` | **`0.132987`** | 2,928s | 22,131,630 (92.1%) | 196,567 | `$5.6115` | `f, h, b` |
| `division-26-specifications` | Electrical | `checks` | **`0.057480`** | 1,475s | 7,412,981 (80.7%) | 147,522 | `$3.6991` | `f, b, h` |
| `data-hall-mep-routing` | Mechanical | `checks` | **`0.000000`** | 1,445s | 7,959,847 (76.6%) | 233,514 | `$5.0008` | `d, h` |
| `foundation-strategy` | Civil | `checks-judge` | **`0.000000`** | 1,814s | 12,469,352 (93.3%) | 102,320 | `$2.8899` | `f, b, h` |
| `seismic-diaphragm-shear` | Structural | `checks` | **`0.000000`** | 914s | 4,515,702 (87.0%) | 123,291 | `$2.0976` | `f, b, h` |

### Discipline Breakdown (`n = 8 / 29` Evaluated)

| Discipline | Total Dev Tasks | Evaluated in `v0` | Evaluated Mean | Tasks |
|---|---|---|---|---|
| **Civil** | 9 | **3** | **`0.294973`** | `emergency-spillway-check` (0.595), `footing-settlement-verification` (0.290), `foundation-strategy` (0.000) |
| **Mechanical** | 7 | **2** | **`0.100775`** | `fire-solve-convergence` (0.202), `data-hall-mep-routing` (0.000) |
| **Electrical** | 9 | **2** | **`0.095233`** | `lv-cable-sizing` (0.133), `division-26-specifications` (0.057) |
| **Structural** | 4 | **1** | **`0.000000`** | `seismic-diaphragm-shear` (0.000) |
| **All** | **29** | **8** | **`0.159617`** | Remaining 21 tasks: 5 broken (`#5`/`#14`), 16 runnable |

## 3. Observed Failure Modes & Harness Bugs to Fix in Phase 3

1. **Spreadsheet formula failure `(f)` — 4 / 4 workbook tasks had 0 formulas:**
   - `foundation-strategy` (`foundation_schedule.xlsx:0`, `constraint_register.xlsx:0`), `division-26-specifications` (`design_basis.xlsx:0`), `seismic-diaphragm-shear` (`seismic_calculations.xlsx:0`, `constraint_register.xlsx:0`), and `lv-cable-sizing` (`calc_book.xlsx:0`, `constraint_register.xlsx:0`) all wrote hardcoded static values with zero `=...` formulas.
2. **Clipped file discovery & binary `read_file` `(b)` — 7 / 8 tasks:**
   - `7 / 8` tasks ran clipped `find ... | head` commands, missing files/revisions.
   - `4 / 8` tasks (`foundation-strategy`, `fire-solve-convergence` ×3, `division-26-specifications`, `seismic-diaphragm-shear` ×5) called `read_file` on binary `.pdf`/`.docx` files, receiving raw `PK\x03\x04` / `%PDF-1.4` bytes.
3. **Offline/package thrashing & giant `<stdin>` heredoc bloat `(h)` — 7 / 8 tasks:**
   - `data-hall-mep-routing` hit 14 non-zero exits including missing packages and offline `pip` SSL retries; `division-26-specifications` hit a `SyntaxError` in a 1,023-line `<stdin>` heredoc (step 75); `lv-cable-sizing` burned **182 steps / 22.13M input tokens** (`$5.61` proj.); `foundation-strategy` burned **130 steps / 12.47M input tokens**.
4. **False-confidence `done` `(d)` / `(g)`:**
   - `data-hall-mep-routing` (`0.000`, also affected by upstream clash/connectivity issue `#10`/`#59`) and `foundation-strategy` (`0.000`) both reported all gates passing in `final_message.md` while failing hard checks.
5. **Runner VM crash / timeout `(a)` / `(h)` on 7–8 task batches:**
   - Batches 2 & 3 crashed the `ubuntu-latest` runner VM (disk/OOM from building multiple ~17 GB world images in one job), and Batch 4 timed out at 330m. Recovery batches should be capped at **≤ 5–6 tasks** per job.

*(Note: `footing-settlement-verification`, `fire-solve-convergence`, and `emergency-spillway-check` were `rubric` tasks graded by the NIM fallback judge (`nvidia/nemotron-3-ultra-550b-a55b`); Stage 2 uses `claude-opus-5-5`.)*

## 4. Recovery Plan for the 21 Missing Tasks

- **5 Known Broken Upstream Images (skip until fixed):** `solar-supplemental-review`, `pre-application-capacity-response`, `solar-witness-test-package`, `permission-to-operate-memo`, `backfeed-energization-reply` (issues `#5` PostgreSQL 13/17 + `#14` Collabora `301→500`).
- **16 Runnable Missing Tasks** (split into smaller ≤ 6-task batches so GitHub-hosted runners do not OOM/disk-crash or hit 330m):
  - **Batch R1 (6 tasks):** `fire-test-validation-memo,landscape-sheet-revision,les-mesh-resolution,heat-rejection-life-cycle-cost,roof-deck-design,data-hall-mep-routing-offset`
  - **Batch R2 (5 tasks):** `data-center-site-model,mv-conveyance-study,cooling-water-flush-plan,fill-compaction-acceptance,eor-review-corrections`
  - **Batch R3 (5 tasks, includes slow 144-tool MCP `#7` / `#36` task `engineers-estimate-check`):** `engineers-estimate-check,frame-extension-method,data-hall-device-takeoff,wind-diaphragm-shear,shoring-design-verification`
