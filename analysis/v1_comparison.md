# `v0-baseline` vs. `v1-frozen` — Complete 2-Trial Analysis (`2 × 29 / 29 ok`)

> **Evaluation provenance & code freeze (`v1-frozen`):**
> - **Frozen harness commit:** `eda5588e733cb6491263147662226ba6e440eec0` (`v1-candidate`; frozen tag `v1-frozen` at `f786651` — `serve.py`, `tools/`, `requirements.txt`, `taskbridge.py` byte-identical & untouched).
> - **Model:** `openai-compatible/nvidia/nemotron-3-ultra-550b-a55b` on free NVIDIA NIM (`NIM_MAX_RPM=10`, `MAX_OUTPUT_TOKENS=32768`, `COMPACT_AT_TOKENS=150000`, all `v1` flags default `"1"`, `MAX_REPAIR_ROUNDS=2`, dataset revision `a10b6d1b56534e2b029615b9df903e13d0a20ad7`).
> - **Complete `experiments.csv` (87 rows = `29 v0` + `29 T1` + `29 T2`, zero cherry-picking):**
>   - **`v0-baseline`:** Runs `#5` (`52794269570`), `#7` (`52904962410`), `#8` (`52958255921`) → `24 ok` + `5 broken_upstream` (`#5`/`#14`).
>   - **`v1-full` Trial 1 (`T1`):** Run `#10` (`52983467014`, 18 `ok`) + Run `#11` (`53080627396`, 11 `ok`) → **`29 / 29 ok`**.
>   - **`v1-full-t2` Trial 2 (`T2`):** Run `#12` (`53131664082`, 23 `ok`) + Run `#13` (`53171868962`, 6 `ok`) → **`29 / 29 ok`**.
> - Raw outputs live outside git under `/tmp/ple-v0`, `/tmp/ple-v1`, `/tmp/ple-v1-recovery`, `/tmp/ple-v1-run12`, and `/tmp/ple-v1-run13`.

---

## 1. Overall Score, Token, Cache, Runtime & Projected Hydrogen Cost

Projected cost uses Dec 2026 Gemini 4 Hydrogen rates (`$1.50/1M` fresh input, `$0.075/1M` cached input read, `$7.50/1M` output+reasoning). Actual NIM dev spend was **`$0.00`**.

| Metric | `v0` (`n=24`) | `v1` **T1** (`n=24`) | `v1` **T2** (`n=24`) | `v1` **2-Trial Mean** (`n=24`) | Delta vs `v0` (`n=24`) | `v1` **T1** (`n=29`) | `v1` **T2** (`n=29`) | `v1` **2T Mean** (`n=29`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Mean score** | `0.141223` | `0.162511` | `0.130322` | **`0.146417`** | **`+0.005194` (`+3.7%`)** | `0.199966` | `0.180227` | **`0.190096`** |
| **Zero-score tasks** | `7` / 24 | `5` / 24 | `5` / 24 | **`5` / 24** | **`-2`** | `5` / 29 | `5` / 29 | `5` / 29 |
| **Total input tokens** | `148.52M` | `174.27M` | `149.11M` | `161.69M` | `+8.9%` | `185.42M` | `156.90M` | `171.16M` |
| **Cached input tokens** | `132.29M` | `160.72M` | `135.57M` | `148.15M` | `+12.0%` | `171.02M` | `142.67M` | `156.85M` |
| **Fresh input tokens** | `16.23M` | **`13.55M`** | **`13.54M`** | **`13.54M`** | **`-16.5%`** | `14.40M` | `14.23M` | `14.31M` |
| **Prefix cache hit rate** | `89.1%` | **`92.2%`** | **`90.9%`** | **`91.6%`** | **`+2.5 pp`** | `92.2%` | `90.9%` | `91.6%` |
| **Output tokens** | `2.62M` | `2.78M` | `2.43M` | `2.61M` | `-0.5%` | `2.88M` | `2.52M` | `2.70M` |
| **Wall runtime (sec)** | `30,790` | `47,318` | `43,778` | `45,548` | `+47.9%` | `51,115` | `47,148` | `49,132` |
| **Proj. H2 cost (total)** | `$53.9050` | `$53.2390` | **`$48.7021`** | **`$50.9706`** | **`-$2.9344` (`-5.4%`)** | `$56.0214` | `$50.9373` | **`$53.4794`** |
| **Proj. H2 cost / task** | `$2.2460` | `$2.2183` | **`$2.0293`** | **`$2.1238`** | **`-$0.1223` (`-5.4%`)** | `$1.9318` | `$1.7565` | **`$1.8441`** |

*(For reference, `v0` all-29 mean counting the 5 broken Solar tasks as `0.0` was `0.116874` vs. `v1` 2-trial all-29 mean **`0.190096`**, reflecting both harness improvements and upstream fixing `#5`/`#14`.)*

**Key scientific takeaway from running 2 full trials:**
- Single-trial NIM `rubric` noise is substantial (`T1` `n=24` was `0.1625`, `T2` was `0.1303`; spread `±0.016` on the mean and up to `±0.27` on individual `rubric` tasks).
- **What improved reproducibly across BOTH trials:**
  1. **Deterministic `checks` (`n=12`):** `0.0819 → 0.0959 (T1) / 0.0869 (T2)` (**2T mean `0.0914`, `+11.6%`**).
  2. **`checks-judge` (`n=3`):** `0.0443 → 0.1507 (T1) / 0.0865 (T2)` (**2T mean `0.1186`, `2.68×`**).
  3. **Structural (`n=4`):** `0.0379 → 0.0988 (T1) / 0.0871 (T2)` (**2T mean `0.0930`, `2.45×`**).
  4. **All 4 `0.000 → positive` flips repeated in BOTH trials** (zero-score tasks stayed `5/24` vs `7/24` in `v0`).
  5. **Fresh input tokens fell `-16.5%` identically in BOTH trials** (`16.23M → 13.55M / 13.54M`), raising cache hit rate `89.1% → 92.2% / 90.9%` and cutting projected Hydrogen cost **`-5.4%`** (`$2.25 → $2.12`/task on `n=24`; **`$1.84`/task** across all 29).

---

## 2. Per-Discipline & Per-Grader Breakdown (`v0` vs. `T1` / `T2` / `2T Mean`)

| Discipline | `n` (`v0` / `v1`) | `v0` | `T1` (`same`) | `T2` (`same`) | `2T Mean` (`same`) | Delta vs `v0` | `2T Mean` (`all 29`) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Civil** | 9 / 9 | `0.2070` | `0.2252` | `0.1750` | `0.2001` | `-0.0069` | `0.2001` |
| **Mechanical** | 7 / 7 | `0.1518` | `0.1594` | `0.1368` | `0.1481` | `-0.0037` | `0.1481` |
| **Electrical** | 4 / 9 | `0.0781` | `0.0905` | `0.0619` | `0.0762` | `-0.0019` | **`0.2560`** |
| **Structural** | 4 / 4 | `0.0379` | **`0.0988`** | **`0.0871`** | **`0.0930`** | **`+0.0551` (`2.45×`)** | **`0.0930`** |

| Grader Type | `n` (`v0` / `v1`) | `v0` | `T1` (`same`) | `T2` (`same`) | `2T Mean` (`same`) | Delta vs `v0` | `2T Mean` (`all 29`) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`rubric`** | 9 / 14 | `0.2526` | `0.2553` | `0.2028` | `0.2291` | `-0.0236` | `0.2900` |
| **`checks`** | 12 / 12 | `0.0819` | **`0.0959`** | **`0.0869`** | **`0.0914`** | **`+0.0095` (`+11.6%`)** | **`0.0914`** |
| **`checks-judge`** | 3 / 3 | `0.0443` | **`0.1507`** | **`0.0865`** | **`0.1186`** | **`+0.0743` (`2.68×`)** | **`0.1186`** |

---

## 3. Complete 29-Task Ledger (`v0` vs. `v1` Trial 1, Trial 2 & 2-Trial Mean)

| Task ID | Discipline | Grader | `v0` | `v1 T1` | `v1 T2` | `v1 2T Mean` | Delta vs `v0` |
|---|---|---|---:|---:|---:|---:|---:|
| `data-hall-mep-routing` | Mechanical | `checks` | `0.0000` | `0.0000` | `0.0000` | `0.0000` | `+0.0000` |
| `fire-test-validation-memo` | Mechanical | `rubric` | `0.2837` | `0.2933` | `0.3173` | `0.3053` | `+0.0216` |
| `data-hall-mep-routing-offset` | Mechanical | `checks` | `0.0000` | `0.0000` | `0.0000` | `0.0000` | `+0.0000` |
| `eor-review-corrections` | Structural | `checks-judge` | `0.0000` | `0.1357` | `0.0463` | **`0.0910`** | **`+0.0910`** |
| `foundation-strategy` | Civil | `checks-judge` | `0.0000` | `0.2062` | `0.0906` | **`0.1484`** | **`+0.1484`** |
| `landscape-sheet-revision` | Civil | `rubric` | `0.0779` | `0.1039` | `0.3506` | **`0.2273`** | **`+0.1494`** |
| `data-center-site-model` *(case study)* | Civil | `checks` | `0.0000` | `0.0000` | `0.0000` | `0.0000` | `+0.0000` |
| `engineers-estimate-check` *(144 MCP `#7`)* | Civil | `rubric` | `0.3043` | `0.0870` | `0.0652` | **`0.0761`** | **`-0.2283`** |
| `footing-settlement-verification` | Civil | `rubric` | `0.2903` | `0.4677` | `0.2742` | **`0.3710`** | **`+0.0806`** |
| `solar-supplemental-review` | Electrical | `rubric` | `NA` | `0.7143` | `0.7143` | **`0.7143`** | `NA` |
| `solar-witness-test-package` | Electrical | `rubric` | `NA` | `0.2836` | `0.3134` | **`0.2985`** | `NA` |
| `frame-extension-method` | Civil | `checks` | `0.2817` | `0.2903` | `0.2796` | `0.2850` | `+0.0033` |
| `fire-solve-convergence` | Mechanical | `rubric` | `0.2016` | `0.3643` | `0.2791` | **`0.3217`** | **`+0.1202`** |
| `les-mesh-resolution` | Mechanical | `rubric` | `0.2073` | `0.1098` | `0.0244` | **`0.0671`** | **`-0.1402`** |
| `mv-conveyance-study` | Electrical | `checks` | `0.0000` | `0.1476` | `0.1248` | **`0.1362`** | **`+0.1362`** |
| `data-hall-device-takeoff` | Electrical | `checks` | `0.1217` | `0.1043` | `0.0000` | `0.0522` | `-0.0696` |
| `division-26-specifications` | Electrical | `checks` | `0.0575` | `0.0000` | `0.0000` | **`0.0000`** | **`-0.0575`** |
| `heat-rejection-life-cycle-cost` | Mechanical | `checks` | `0.2286` | `0.1429` | `0.2143` | `0.1786` | `-0.0500` |
| `cooling-water-flush-plan` | Mechanical | `checks` | `0.1417` | `0.2056` | `0.1222` | `0.1639` | `+0.0222` |
| `wind-diaphragm-shear` | Structural | `checks` | `0.0540` | `0.0000` | `0.0778` | `0.0389` | `-0.0151` |
| `seismic-diaphragm-shear` | Structural | `checks` | `0.0000` | `0.1882` | `0.1529` | **`0.1706`** | **`+0.1706`** |
| `roof-deck-design` | Structural | `checks` | `0.0976` | `0.0714` | `0.0714` | `0.0714` | `-0.0262` |
| `fill-compaction-acceptance` | Civil | `rubric` | `0.0926` | `0.1944` | `0.1481` | **`0.1713`** | **`+0.0787`** |
| `shoring-design-verification` | Civil | `rubric` | `0.2213` | `0.1639` | `0.1230` | `0.1434` | `-0.0779` |
| `emergency-spillway-check` | Civil | `rubric` | `0.5946` | `0.5135` | `0.2432` | **`0.3784`** | **`-0.2162`** |
| `pre-application-capacity-response` | Electrical | `rubric` | `NA` | `0.7179` | `0.8718` | **`0.7949`** | `NA` |
| `permission-to-operate-memo` | Electrical | `rubric` | `NA` | `0.0682` | `0.0682` | **`0.0682`** | `NA` |
| `backfeed-energization-reply` | Electrical | `rubric` | `NA` | `0.1148` | `0.1311` | **`0.1230`** | `NA` |
| `lv-cable-sizing` | Electrical | `checks-judge` | `0.1330` | `0.1101` | `0.1226` | `0.1164` | `-0.0166` |

---

## 4. Honest Regressions & High-Value Phase 5 Targets

### Reproducible `0.000 → positive` wins (both trials)
- `seismic-diaphragm-shear` (`checks`): `0.000 → 0.188 / 0.153` (**`+0.171` avg**)
- `foundation-strategy` (`checks-judge`): `0.000 → 0.206 / 0.091` (**`+0.148` avg**)
- `mv-conveyance-study` (`checks`): `0.000 → 0.148 / 0.125` (**`+0.136` avg**)
- `eor-review-corrections` (`checks-judge`): `0.000 → 0.136 / 0.046` (**`+0.091` avg**)

### Reproducible regressions (both trials — investigate in Phase 5!)
- **`engineers-estimate-check` (144-tool MCP `#7`):** `0.304 → 0.087 / 0.065` (**`-0.228` avg**). Both `v1` trials finished fast (28 steps, 0 non-zero exits) — test `ENABLE_MCP_FILTER=0` or `ENABLE_VERIFY_GATE=0` in Phase 5 to check if lazy discovery (`mcp_search`/`mcp_describe`) hurt recall vs `v0`'s `mcp_find`.
- **`division-26-specifications` (`checks`):** `0.057 → 0.000 / 0.000` (**`-0.057` avg**). Hardcoded Excel workbooks (`xlsx_zero_warn=3`) persisted despite warnings.
- **`les-mesh-resolution` (`rubric`):** `0.207 → 0.110 / 0.024` (**`-0.140` avg**).
- **`emergency-spillway-check` (`rubric`):** `0.595 → 0.514 / 0.243` (**`-0.216` avg**, large `T1→T2` judge variance).
- **`shoring-design-verification` (`rubric`):** `0.221 → 0.164 / 0.123` (**`-0.078` avg**).
- **`roof-deck-design` (`checks`):** `0.098 → 0.071 / 0.071` (**`-0.026` avg**).
- **Single-trial wobble:** `wind-diaphragm-shear` flipped `0.054 → 0.000 (T1) / 0.078 (T2)` (`-0.015` avg); `data-hall-device-takeoff` dropped `0.122 → 0.104 (T1) / 0.000 (T2)` (`-0.070` avg).

---

## 5. `v1` Telemetry (`T1` canonical `n=29`) & Case Study

- `/tmp/ple_tools/pdf_*.py`: **24 / 29 tasks** (`284` calls)
- `/tmp/ple_tools/xlsx_audit.py`: **18 / 29 tasks** (`58` calls)
- Tool-output spill (`/tmp/ple_spill_*`): **28 / 29 tasks**
- Pre-`done` verifier gate: **22 / 29 tasks**
- Clipped `find | head`: dropped **`21 / 24` (`87.5%`) → `3 / 29` (`10.3%`)**
- `<stdin>` heredoc crashes: dropped **`10 / 24` (`41.7%`) → `4 / 29` (`13.8%`)**
- **Case study (`data-center-site-model`):** `0.000` in `v0`, `T1`, and `T2`, while runtime dropped **`1,967s → 1,012s` (`-48.6%`)** and projected Hydrogen cost dropped **`$5.1464 → $1.4391` (`-72.0%`)** in `T1`.

---

## 6. Code Freeze Status (`v1-frozen`)

Phase 4 is **complete** (`2 × 29 / 29 ok` tasks logged in [experiments.csv](experiments.csv)). Harness code (`serve.py`, `tools/`, `requirements.txt`, `taskbridge.py`) remains frozen at **`v1-frozen`**. Next: execute Phase 5 controlled ablations & cross-model comparison per [phase5_plan.md](phase5_plan.md).
