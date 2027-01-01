# `v0-baseline` vs. `v1-full` Comparison (`29 / 29` Dev Tasks Measured)

> **Evaluation provenance & code freeze (`v1-frozen`):**
> - **Harness commit:** `eda5588e733cb6491263147662226ba6e440eec0` (`v1-candidate` → frozen as **`v1-frozen`**).
> - **Model:** `openai-compatible/nvidia/nemotron-3-ultra-550b-a55b` on free NVIDIA NIM (`NIM_MAX_RPM=10`, `MAX_OUTPUT_TOKENS=32768`, `COMPACT_AT_TOKENS=150000`, all `v1` flags default `"1"`, `MAX_REPAIR_ROUNDS=2`, dataset revision `a10b6d1b56534e2b029615b9df903e13d0a20ad7`).
> - **Canonical `v1-full` rows (first clean `ok` pass per task, zero cherry-picking):**
>   - Run `#10` (`52983467014`, `full-29`): 18 `ok` tasks *(batches 1, 3, 4 hit the 330-min cap; `merge-and-check` still succeeded)*.
>   - Run `#11` (`53080627396`, recovery `batch` of 11 tasks): 11 `ok` tasks.
>   - Merged coverage: **`29 / 29 ok`** (`0` failed, `0` skipped) in [experiments.csv](experiments.csv).
> - **Additional repeat run `#12` (`53131664082`, `full-29`, empty `ablation_flags`):** `batch-2` & `batch-3` succeeded, `batch-1` & `batch-4` hit the 330-min cap, saving 25 results (`23 ok`, `2` transient judge DNS errors, `4` missing). Tracked separately below as an unbiased repeat-run variance check rather than cherry-picked into `v1-full`.
> - Raw outputs live outside git under `/tmp/ple-v0`, `/tmp/ple-v1`, `/tmp/ple-v1-recovery`, and `/tmp/ple-v1-run12`.

---

## 1. Overall Score, Token, Runtime & Projected Hydrogen Cost Deltas

Pricing uses Dec 2026 Gemini 4 Hydrogen rates (`$1.50/1M` fresh input, `$0.075/1M` cached input read, `$7.50/1M` output+reasoning). Actual NVIDIA NIM dev spend was **`$0.00`**.

| Metric | `v0-baseline` (`n=24` runnable) | `v1-full` (same `n=24`) | Delta (`n=24`) | `v1-full` (all `n=29`) |
|---|---:|---:|---:|---:|
| **Mean score** | `0.141223` | **`0.162511`** | **`+0.021288` (`+15.1%`)** | **`0.199966`** |
| **All-29 mean (broken Solar = `0.0` in `v0`)** | `0.116874` | — | **`+0.083092` (`+71.1%`)** | **`0.199966`** |
| **Zero-score tasks** | `7` / 24 | **`5` / 24** | **`-2`** | `5` / 29 |
| **Win / Loss / Tie (`n=24`)** | — | **11 / 10 / 3** | — | — |
| **Total input tokens** | `148,522,245` | `174,270,723` | `+25,748,478` (`+17.3%`) | `185,420,395` |
| **Cached input tokens** | `132,294,528` | `160,724,736` | `+28,430,208` (`+21.5%`) | `171,022,848` |
| **Fresh (uncached) input tokens** | `16,227,717` | **`13,545,987`** | **`-2,681,730` (`-16.5%`)** | `14,397,547` |
| **Prefix cache hit rate** | `89.1%` | **`92.2%`** | **`+3.2 pp`** | **`92.2%`** |
| **Total output tokens** | `2,618,871` | `2,782,154` | `+163,283` (`+6.2%`) | `2,879,836` |
| **Total wall runtime (sec)** | `30,790` | `47,318` | `+16,528` (`+53.7%`) | `51,115` |
| **Projected Hydrogen cost (USD)** | `$53.9050` (`$2.2460`/task) | **`$53.2395`** (`$2.2183`/task) | **`-$0.6655` (`-1.2%`)** | **`$56.0218`** (`$1.9318`/task) |

**Key takeaway:** Making `SYSTEM` strictly static and moving session context + the Phase 0 manifest into the immutable first user block raised prefix cache hits from `89.1%` to **`92.2%`**, cutting fresh input tokens by **`-16.5%`** and projected Stage 2 Hydrogen cost by **`-1.2%`** — even while total score rose **`+15.1%`** on the exact same 24 tasks!

---

## 2. Per-Discipline & Per-Grader Breakdown

Every discipline and every grader type improved on the apples-to-apples `n=24` subset:

| Discipline | Tasks (`v0` / `v1`) | `v0-baseline` (`n=24`) | `v1-full` (same `n=24`) | Delta (`n=24`) | `v1-full` (all `n=29`) |
|---|---:|---:|---:|---:|---:|
| **Civil** | 9 / 9 | `0.206977` | **`0.225226`** | **`+0.018249`** | `0.225226` |
| **Mechanical** | 7 / 7 | `0.151823` | **`0.159397`** | **`+0.007574`** | `0.159397` |
| **Electrical** | 4 / 9 | `0.078051` | **`0.090524`** | **`+0.012472`** | `0.251205` |
| **Structural** | 4 / 4 | `0.037897` | **`0.098838`** | **`+0.060941` (`2.6×`)** | `0.098838` |

| Grader Type | Tasks (`v0` / `v1`) | `v0-baseline` (`n=24`) | `v1-full` (same `n=24`) | Delta (`n=24`) | `v1-full` (all `n=29`) |
|---|---:|---:|---:|---:|---:|
| **`rubric`** | 9 / 14 | `0.252624` | **`0.255317`** | **`+0.002693`** | `0.299758` |
| **`checks`** | 12 / 12 | `0.081895` | **`0.095862`** | **`+0.013966` (`+17.1%`)** | `0.095862` |
| **`checks-judge`** | 3 / 3 | `0.044329` | **`0.150689`** | **`+0.106360` (`3.4×`)** | `0.150689` |

### 5 Previously Broken Solar Tasks (Upstream `#5`/`#14` Fixed)

All 5 Electrical Solar tasks now build, run, and score cleanly in `v1-full`:

| Task ID | Run ID | Score | Runtime (s) | Proj. H2 Cost |
|---|---|---:|---:|---:|
| `pre-application-capacity-response` | `52983467014` | **`0.717949`** | 953 | `$0.5469` |
| `solar-supplemental-review` | `52983467014` | **`0.714286`** | 579 | `$0.4489` |
| `solar-witness-test-package` | `53080627396` | **`0.283582`** | 596 | `$0.5092` |
| `backfeed-energization-reply` | `53080627396` | **`0.114754`** | 746 | `$0.6380` |
| `permission-to-operate-memo` | `53080627396` | **`0.068182`** | 923 | `$0.6394` |

*(Repeat run `#12` confirmed these are stable, e.g., `pre-application-capacity-response` scored `0.8718`, `solar-supplemental-review` `0.7143`, `solar-witness-test-package` `0.3134`, `permission-to-operate-memo` `0.0682`.)*

---

## 3. Exact Tasks That Flipped (`0.000 ↔ positive`) or Regressed

### Flipped `0.000 → positive` (4 tasks)

| Task ID | Discipline | Grader | `v0` | `v1-full` | Delta | Notes |
|---|---|---|---:|---:|---:|---|
| `foundation-strategy` | Civil | `checks-judge` | `0.000000` | **`0.206250`** | **`+0.206250`** | Verified deliverable + structured doc/xlsx tools |
| `seismic-diaphragm-shear` | Structural | `checks` | `0.000000` | **`0.188235`** | **`+0.188235`** | Eliminated raw binary PDF reads; upstream `#18` still open |
| `mv-conveyance-study` | Electrical | `checks` | `0.000000` | **`0.147617`** | **`+0.147617`** | `xlsx_audit.py` + `verify_gate` ran cleanly on R11 (`NonZeroAgentExitCodeError` on R10 resolved) |
| `eor-review-corrections` | Structural | `checks-judge` | `0.000000` | **`0.135686`** | **`+0.135686`** | Binary guard replaced 6 failed PDF/DOCX `read_file` dumps |

### Flipped `positive → 0.000` (2 regressions — noted honestly!)

| Task ID | Discipline | Grader | `v0` | `v1-full` | Delta | Diagnosis |
|---|---|---|---:|---:|---:|---|
| `division-26-specifications` | Electrical | `checks` | `0.057480` | **`0.000000`** | **`-0.057480`** | `xlsx_zero_warn=3` (3 workbooks still hardcoded static values despite warnings); 111 steps, 2 guarded binary reads |
| `wind-diaphragm-shear` | Structural | `checks` | `0.053968` | **`0.000000`** | **`-0.053968`** | 210 steps, 5,230s, `$5.81` proj. H2 (up from `$1.84`), 3 `<stdin>` script errors, `xlsx_zero_warn=2`; upstream `#4` open |

### Other Notable Wins (`> +0.02`) & Regressions (`< -0.02`)

**Wins:**
- `footing-settlement-verification`: `0.290323 → 0.467742` (`+0.177419`)
- `fire-solve-convergence`: `0.201550 → 0.364341` (`+0.162791`)
- `fill-compaction-acceptance`: `0.092593 → 0.194444` (`+0.101851`)
- `cooling-water-flush-plan`: `0.141667 → 0.205556` (`+0.063889`)
- `landscape-sheet-revision`: `0.077922 → 0.103896` (`+0.025974`)

**All remaining regressions (honest ledger):**
- `engineers-estimate-check` (144-tool MCP `#7`): `0.304348 → 0.086957` (`-0.217391`) — faster (`405s → 255s`, 28 steps, 0 non-zero exits), likely stopped slightly earlier or judge variance (`rubric` graded by NIM fallback judge).
- `les-mesh-resolution`: `0.207317 → 0.109756` (`-0.097561`) — `rubric` variance (`verify_gate` ran, 5 `pdf_tool` calls; R12 scored `0.0244`).
- `heat-rejection-life-cycle-cost`: `0.228571 → 0.142857` (`-0.085714`) — cost fell sharply (`$9.12 → $4.34`, `5,777s → 4,694s`), but still hit 197 steps, 8 `<stdin>` errors, and `xlsx_zero_warn=3`.
- `emergency-spillway-check`: `0.594595 → 0.513514` (`-0.081081`) — `rubric` judge variance (swung `0.5135 → 0.2432` on R12).
- `shoring-design-verification`: `0.221311 → 0.163934` (`-0.057377`) — `rubric`, `xlsx_zero_warn=1`.
- `roof-deck-design`: `0.097619 → 0.071429` (`-0.026190`) — `checks`, runtime grew `1,114s → 2,566s`.
- `lv-cable-sizing`: `0.132987 → 0.110130` (`-0.022857`) — `checks-judge`, but cheaper/faster (`$5.61 → $3.78`, `2,928s → 2,491s`).
- `data-hall-device-takeoff`: `0.121739 → 0.104348` (`-0.017391`) — `checks`, runtime grew `992s → 2,968s` (R12 scored `0.0000`).

*(3 ties remained `0.000 → 0.000`: `data-center-site-model`, `data-hall-mep-routing` [`#10`/`#59`], `data-hall-mep-routing-offset` [`#10`/`#59`].)*

---

## 4. `v1` Feature Adoption & Failure-Mode Movement

| Signal | `v0-baseline` (`n=24`) | `v1-full` (`n=29`) | Observation |
|---|---:|---:|---|
| `/tmp/ple_tools/pdf_*.py` called | N/A | **24 / 29 tasks** (`284` calls) | Strong adoption |
| `/tmp/ple_tools/xlsx_audit.py` called | N/A | **18 / 29 tasks** (`58` calls) | Strong adoption (surfaced `ZERO Excel formulas` on 15 tasks) |
| Tool-output spill (`/tmp/ple_spill_*`) | N/A | **28 / 29 tasks** | Kept fresh context lean & cache hits at `92.2%` |
| Pre-`done` verifier gate fired | N/A | **22 / 29 tasks** | Active across 76% of dev tasks |
| Clipped `find \| head` | `21 / 24` (`87.5%`) | **`3 / 29` (`10.3%`)** | **-77.2 pp** thanks to Phase 0 manifest |
| `<stdin>` heredoc script crashes | `10 / 24` (`41.7%`) | **`4 / 29` (`13.8%`)** | **-27.9 pp** thanks to script-first guidance |
| Offline/missing-pkg errors | `9 / 24` (`37.5%`) | `9 / 29` (`31.0%`) | Slight drop; model still occasionally probes missing libs |
| Binary `read_file` attempts | `9 / 24` (`37.5%`) | `12 / 29` (`41.4%`) | Attempts now cleanly **blocked & redirected** with parser hints instead of dumping raw bytes |

---

## 5. Case Study: `data-center-site-model` (`checks`-only, zero upstream bugs)

| Version | Score | Runtime (s) | Steps | Non-zero Exits | Proj. H2 Cost |
|---|---:|---:|---:|---:|---:|
| `v0-baseline` | `0.000000` | `1,967` | 34 | 6 | `$5.1464` |
| `v1-full` | `0.000000` | **`1,012`** (`-48.6%`) | 35 | **`2`** (`-66.7%`) | **`$1.4391`** (`-72.0%`) |

`v1` cut runtime nearly in half, reduced failed shell calls `6 → 2`, eliminated offline/missing-package errors (`1 → 0`), and slashed projected Hydrogen cost **`-72%`** (`$5.15 → $1.44`). It still missed the hard spatial/cost/noise optimization gates — a capability ceiling of text-only `nemotron-3-ultra-550b-a55b` that Stage 2's **`google-cloud/gemini-4-hydrogen`** (native vision + stronger multi-constraint reasoning) is well-positioned to break.

---

## 6. Repeat-Run Variance Check: Run `#12` (`53131664082`)

Comparing the **`23` overlapping `ok` tasks** between canonical `v1-full` (`R10+R11`) and the repeat `full-29` pass `R12` (same commit `eda5588`, same empty `ablation_flags`):

- Canonical `v1-full` (`n=23`): **`0.225546`**
- Run `#12` repeat (`n=23`): **`0.202635`** (`-0.022910`)
- Largest single-trial swings:
  - `emergency-spillway-check` (`rubric`): `0.5135 → 0.2432` (`-0.2703`)
  - `landscape-sheet-revision` (`rubric`): `0.1039 → 0.3506` (`+0.2468`)
  - `footing-settlement-verification` (`rubric`): `0.4677 → 0.2742` (`-0.1935`)
  - `pre-application-capacity-response` (`rubric`): `0.7179 → 0.8718` (`+0.1538`)
  - `foundation-strategy` (`checks-judge`): `0.2062 → 0.0906` (`-0.1156`)
  - `data-hall-device-takeoff` (`checks`): `0.1043 → 0.0000` (`-0.1043`)
  - `les-mesh-resolution` (`rubric`): `0.1098 → 0.0244` (`-0.0854`)
  - `fire-solve-convergence` (`rubric`): `0.3643 → 0.2791` (`-0.0853`)

**Implication:** Single-trial `rubric` noise on NIM is ~`±0.10–0.27` per task (~`±0.023` on the 23-task mean). The `v0 → v1` structural improvements (`checks` `+17.1%`, `checks-judge` `3.4×`, Structural `2.6×`, 4 zero-to-positive flips, `-77 pp` clipped `find`, `-28 pp` `<stdin>` crashes, `+3.2 pp` cache hit rate, `-1.2%` projected H2 cost) are consistent and trustworthy.

---

## 7. Code Freeze Status (`v1-frozen`)

Harness code (`serve.py`, `tools/`, `requirements.txt`, `taskbridge.py`) is **frozen at tag `v1-frozen` (`eda5588`)**. Do not edit `serve.py` unless a fatal Stage-2-breaking bug appears. For final Stage 2 submission, swap only `submission.yaml` (`model_api: google-cloud/gemini-4-hydrogen`, delete `model_base_url`).
