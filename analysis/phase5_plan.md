# Phase 5 Execution Plan — Controlled Ablations & Cross-Model Comparison

> **Precondition:** Start Phase 5 jobs **only after Run `#13` (`53171868962`) finishes** and Trial 2 (`R12+R13`) is merged into [experiments.csv](experiments.csv) and [v1_comparison.md](v1_comparison.md). Keep `v1-frozen` harness code (`serve.py`, `tools/`, `requirements.txt`, `taskbridge.py`) **untouched on `main`**.

---

## 1. Execution Order & Rate-Limit Rule

Run **one workflow at a time** (wait for completion/timeout before dispatching the next) so 4 concurrent matrix jobs never share and overflow NVIDIA NIM's ~40 RPM free-tier cap (`NIM_MAX_RPM=10` per runner job).

| Step | Sub-Task | Branch | Workflow Settings (`mode: batch`) | Tasks (`n`) | Purpose |
|---|---|---|---|---:|---|
| **P5.0** | **Phase 4 Gate** | `main` | Verify Run `#13` (`53171868962`) completed | 6 | Finish Trial 2 (29/29) & update Phase 4 CSV/MD |
| **P5.1** | Ablation: no verify gate | `main` | `ablation_flags: ENABLE_VERIFY_GATE=0` | 9 | Measure impact of pre-`done` verifier gate |
| **P5.2** | Ablation: no doc tools | `main` | `ablation_flags: ENABLE_DOC_TOOLS=0` | 9 | Measure impact of PDF/XLSX CLIs & binary/syntax guards |
| **P5.3** | Repair scaling `r=0` | `main` | `ablation_flags: MAX_REPAIR_ROUNDS=0` | 9 | Repair budget curve point 0 (vs frozen `v1` default `r=2`) |
| **P5.4** | Repair scaling `r=1` | `main` | `ablation_flags: MAX_REPAIR_ROUNDS=1` | 9 | Repair budget curve point 1 (plateau / cost curve) |
| **P5.5** | Ablation: no inventory | `main` | `ablation_flags: ENABLE_INVENTORY=0` | 9 | Measure Phase 0 manifest (include honest negative/neutral findings) |
| **P5.6** | Cross-model VL (`120B`) | `exp/nemotron-vl-120b` | `submission.yaml` → `openai-compatible/nvidia/nemotron-3.5-super-vl-120b-a12b` | 14 | Smoke first, then 14-task run (native vision, 120B MoE vs 550B text) |
| **P5.7** | AI Studio spot-checks (daily, after 1:30 PM IST) | `exp/ai-studio-spotcheck` | `submission.yaml` → `gemini/gemini-4-hydrogen` (no `model_base_url`; optional `gemini/gemini-3.8-flash`) | 1–2 / day | End-to-end Stage 2 API check, implicit caching & `reasoning_tokens` |

---

## 2. Exact Task Sets

### A. 9 Highest-Signal Ablation Tasks (P5.1–P5.5)
Covers all **4 disciplines** (Civil 4, Structural 2, Electrical 2, Mechanical 1), all **3 grader types** (`checks` 4, `rubric` 3, `checks-judge` 2), biggest `v0→v1` wins, biggest regressions, the 144-tool MCP world (`#7`), and the tracked case study (`data-center-site-model`). Auto-chunks into `4 + 4 + 1` parallel jobs:

```text
seismic-diaphragm-shear,mv-conveyance-study,foundation-strategy,eor-review-corrections,footing-settlement-verification,fire-solve-convergence,engineers-estimate-check,division-26-specifications,data-center-site-model
```

### B. 14 Cross-Model Tasks (`exp/nemotron-vl-120b`, P5.6)
Adds 5 more high-signal/visual tasks (incl. Solar, roof deck drawings, HVAC, spillway, device takeoff) to the 9 ablation tasks. Auto-chunks into `4 + 4 + 4 + 2` parallel jobs:

```text
seismic-diaphragm-shear,mv-conveyance-study,foundation-strategy,eor-review-corrections,footing-settlement-verification,fire-solve-convergence,engineers-estimate-check,division-26-specifications,data-center-site-model,solar-supplemental-review,cooling-water-flush-plan,roof-deck-design,emergency-spillway-check,data-hall-device-takeoff
```

*(Note: `serve.py`'s `detect_profile()` already routes `nemotron-3.5-super-vl-120b-a12b` into the `nim` profile automatically — zero code edits required.)*

### C. Daily AI Studio Free-Tier Spot-Checks (`exp/ai-studio-spotcheck`, P5.7)
Run after **1:30 PM IST** using `secrets.GEMINI_API_KEY` (verified model IDs in `/tmp/ple/docs/models.md`: `google-cloud/gemini-4-hydrogen` → `gemini/gemini-4-hydrogen`, `google-cloud/gemini-3.8-flash` → `gemini/gemini-3.8-flash`):

- **Day 1:** `data-center-site-model` *(case study, `checks`, spatial/vision)*
- **Day 2:** `seismic-diaphragm-shear,footing-settlement-verification` *(PDF drawings + fast rubric)*
- **Day 3:** `engineers-estimate-check,solar-supplemental-review` *(144-tool MCP `#7` + high-score check)*
- **Optional Flash check:** `gemini/gemini-3.8-flash` on `data-center-site-model,footing-settlement-verification`

---

## 3. Completion & Timeout-Check Protocol

After dispatching each sub-task (`P5.1`–`P5.7`):
1. Poll status with `gh run view <run_id> --json status,conclusion,jobs` every ~30 minutes (or when GitHub Mobile sends completion notification).
2. On completion (`success`, `failure`, or `cancelled` at the 330-min cap):
   - Download artifacts to `/tmp/ple-p5/<subtask_id>/` (outside git).
   - Check for missing tasks or transient judge DNS errors (`Temporary failure in name resolution`); re-run only failed/missing IDs if needed.
   - Append exact rows to [experiments.csv](experiments.csv) using the standard Hydrogen cost formula (`$1.50/1M` fresh input, `$0.075/1M` cached read, `$7.50/1M` output+reasoning).
   - Proceed to the next sub-task **only after** the previous run is `completed`.
3. Summarize all ablation deltas, repair-round scaling curve (`r=0,1,2`), honest negative/neutral findings, `120B VL` vs `550B Ultra` cross-model table, and Hydrogen/Flash API spot-check traces in `analysis/phase5_ablations.md`.
