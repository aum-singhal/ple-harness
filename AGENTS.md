# AGENTS.md — PLE Harness Guidelines

This repository is an agent harness submission for **Physical-Engineering's Last Exam (PLE)**. It starts from `google-research/ple`'s `sample_submissions/custom-openai/`.

## Session Boundaries (Must Follow)

Every agent/run must honour these boundaries to avoid silent disqualifications or wasted GitHub Actions jobs:

1. **Fair play & hygiene:** No hard-coded task IDs, no reading reference graders/outputs at runtime, no `.env`/API keys/raw Hugging Face caches in git, and no Git LFS or symlinks inside `artifacts/`.
2. **Stage 2 container contract:** Everything installed by `submission.yaml` lives under `/opt/harness` (`<= 2 GiB` compressed, `uv venv --python 3.12 /opt/harness/venv`, 30-min build timeout, `serve` binds `0.0.0.0:$PORT` within 120s). Runtime sandbox per task: 2 CPUs, 4 GB RAM, 1 GB writable `/tmp` & `$HOME`, 6-hr limit, no web search or external APIs.
3. **Artifact limits:** `artifacts/` must be an unpacked directory at repo root, `<= 512 MiB` and `<= 10,000` files, produced by `eval/run.py`.

## Hard Rules

- **No hard-coded task IDs or task-specific outputs.** The harness must generalize to the 56 hidden Stage 2 test tasks. Reading `artifacts/` or reference graders/outputs at build or run time is forbidden and stripped by the evaluator.
- **No secrets or raw caches in the repo.** Never commit API keys, tokens, `.env` files, or raw Hugging Face caches. Read model configuration only from the evaluator-injected environment variables (`MODEL_BASE_URL`, `MODEL_API_KEY`, `MODEL_NAME`, `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `ANTHROPIC_BASE_URL`, `ANTHROPIC_API_KEY`, `GOOGLE_GEMINI_BASE_URL`, `GEMINI_API_KEY`).
- **No provider-hosted tools.** Gemini Google Search / URL context / code execution, Claude web search / web fetch / code execution, and OpenAI `web_search_options` / hosted tools are rejected with HTTP `400`. Use only function tools executed inside the task container.
- **No symlinks or Git LFS.** Commit regular files directly (including inside `artifacts/`). Avoid git submodules unless they use public `https://` URLs. Keep `core.autocrlf` from converting shell scripts to CRLF.

## Build & Runtime Bundle Constraints

- **Install everything under `/opt/harness`.** Packages installed via `apt-get` do not carry over from the build container to the serve container.
- **Use `uv venv --python 3.12 /opt/harness/venv`.** Do **not** use `python3 -m venv`, which symlinks to Debian's Python outside `/opt/harness`.
- Build limits: 30 minutes max; `/opt/harness` <= 2 GiB packed and <= 8 GiB unpacked; no single file > 8 GiB; no filename or symlink target > 1,024 chars; repository including `.git` history <= 1 GiB.
- Serve container limits: `linux/amd64`, unprivileged `uid 1000`, read-only root FS, 2 CPUs, 4 GB RAM, 512 processes, 1 GB writable `/tmp`, 1 GB writable `$HOME`, 6-hour per-task limit, no web search or external APIs. Must accept WebSocket connections on `0.0.0.0:$PORT` within 120 seconds.
- Do not put harness code in folders named `artifacts/`, `artifact/`, `Artifacts/`, `dev_artifacts/`, `dev-artifacts/`, or `runs/<run>/artifacts/` — the build strips them.

## `artifacts/` Submission Limits

- Unpacked directory at repo root, produced by `eval/run.py`.
- Whole `artifacts/` directory: **<= 512 MiB** and **<= 10,000 files**.
- Per task folder: **<= 256 MiB** and **<= 2,000 deliverable files**.
- Single deliverable file: **<= 95 MiB** (GitHub refuses files > 100 MiB).
- Other caps: `final_message.md` <= 1 MiB, `deleted.txt` <= 256 KiB, `trajectory.json` <= 32 MiB, `manifest.json` <= 4 MiB.
- Never commit archives (`artifacts.zip`, `artifacts.tar.gz`) instead of the unpacked folder.
- Never use Git LFS or symlinks inside `artifacts/`.
- Always commit harness files and `artifacts/` together in a single commit so `manifest.json`'s harness digest matches.

## Handling 100+ MCP Tools (`google-research/ple#7`)

- Some dev/hidden tasks expose more MCP tools than common per-request endpoint limits (for example, `engineers-estimate-check` exposes **144 MCP tools** across 8 servers: calendar 17, excel 32, filesystem 6, mail 7, pdfs 5, powerpoint 38, stirrup 2, word 37 — exceeding the 128-tool cap on some OpenAI-compatible endpoints and producing HTTP `400` `"tools array too long"`).
- Keep the harness's discovery fallback intact in `serve.py`: expose MCP tools directly only when the combined catalog is small (up to 128 total tools and < 40,000 characters of schema JSON). When larger, list available MCP servers in the prompt and expose `mcp_find` and `mcp_call` for on-demand discovery and invocation.
- Do not drop or silently break MCP tool access when modifying tool registration or prompt construction.

## Gemini & Model Thinking Parameter Compatibility

Check compatibility in `/tmp/ple/docs/models.md` before changing model call parameters, `REASONING_EFFORT`, or SDK usage:

- **Default effort:** When omitted, the gateway and `kit/model_proxy` default to each model's highest setting (`max` for Claude and GLM; `xhigh` / `XHIGH` for Gemini 4 Neon, Gemini 4 Hydrogen, and Gemini Helium; `high` for the other Gemini models and `gpt-oss`).
- **Gemini 4 models & Gemini Helium** (1,048,576 shared context window; up to 65,536 output tokens per standard request, 32,768 non-streaming for Argon/Carbon):
  - `gemini-4-argon`, `gemini-4-carbon`: accept `low`, `medium`, `high` (`max`/`xhigh` map to `high` on Chat Completions proxy). On the Gemini API, Argon also accepts `MAX`, **but Argon reasons less at `MAX` than at `high`**.
  - `gemini-4-neon`, `gemini-4-hydrogen`: accept `low`, `medium`, `high`, `xhigh` (`max` maps to `xhigh` on Chat Completions proxy).
  - `gemini-helium`: accepts `minimal`, `low`, `medium`, `high`, `xhigh` (`max` maps to `xhigh` on Chat Completions proxy).
  - **All five reject `thinkingBudget` (even `0`) with HTTP `400`.** In Chat Completions, a `thinking` budget is ignored and the model falls back to its default level.
- **Claude Opus 5.5 (`google-cloud/claude-opus-5-5`):**
  - Rejects `temperature`, `top_p`, `top_k`, `budget_tokens`, `thinking: {"type": "disabled"}`, and forced `tool_choice` (`required`/named function or `any`/`tool`) with HTTP `400`. Use `tool_choice: "auto"` or `"none"`, set `max_tokens` generously (e.g. `32000`), and preserve explicit prompt-cache breakpoints (`"cache_control": {"type": "ephemeral"}`) on the system prompt and newest message.
- **Streaming & retries:** Stream long generations; retry `429`, `5xx`, timeouts, dropped connections, and incomplete streams with exponential backoff while discarding partial responses. Never retry `400` without modifying the request. Preserve provider-specific assistant fields (Gemini thought signatures, Claude signed thinking blocks).

## Local Development Workflow

- Keep `google-research/ple` cloned outside this repo at `/tmp/ple` (never commit it).
- Verify submission config, bundle, and artifacts from `/tmp/ple`:
  - `uv run python -m kit validate <repo>`
  - `uv run python -m kit artifacts <repo>`
  - `uv run python -m kit check <repo> --env-file local.env`
  - `uv run python eval/run.py <repo> --env-file local.env`
