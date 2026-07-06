# JioPC Automated Testing Agent

A command-line validation framework for JioPC OS Image patches. The agent verifies that web apps are reachable, native applications launch and remain healthy, and all expected applications are present in their correct desktop folders and start-menu categories. Results are written to a structured log file; an optional LLM analysis layer reads that log and produces a plain-language PROMOTE / HOLD recommendation.

**Platform:** Ubuntu 24.04 + LxQt · **Language:** Python 3.11+ · **Runtime:** user-space only, no root required

---

## Table of Contents

1. [Requirements](#1-requirements)
2. [Installation](#2-installation)
3. [Quick Start](#3-quick-start)
4. [Running the Agent](#4-running-the-agent)
5. [Configuring the LLM Analysis Layer](#5-configuring-the-llm-analysis-layer)
6. [Understanding the Log](#6-understanding-the-log)
7. [Trend Analysis](#7-trend-analysis)
8. [CI / CD Integration](#8-ci--cd-integration)
9. [Project Structure](#9-project-structure)
10. [Performance Targets](#10-performance-targets)
11. [Constraints](#11-constraints)

---

## 1. Requirements

| Requirement | Detail |
|---|---|
| OS | Ubuntu 24.04 LTS + LxQt (the JioPC lower environment) |
| Python | 3.11 or later |
| Display server | X11 or XWayland (required by Playwright Chromium for Part A) |
| Network access | Required for Part A web tests and LLM analysis; not required for Part B or Part C |
| Privileges | User-space only — no `sudo` at runtime |

---

## 2. Installation

```bash
# 1. Clone or extract the source
cd jiopc-testing-agent

# 2. (Recommended) Create a virtual environment
python3 -m venv env
source env/bin/activate

# 3. Install Python dependencies
pip install -r requirements.txt

# 4. Download the Playwright Chromium browser
playwright install chromium
```

### Python dependencies (`requirements.txt`)

```
certifi==2026.6.17
charset-normalizer==3.4.7
greenlet==3.5.3
idna==3.18
playwright==1.61.0
psutil==7.2.2
pyee==13.0.1
python-dotenv==1.2.2
pyxdg==0.28
PyYAML==6.0.3
requests==2.34.2
typing_extensions==4.16.0
urllib3==2.7.0
xdg==6.0.0
```

---

## 3. Quick Start

```bash
# Full test run against the default config
python jiopc_agent.py --config jiopc-agent.yaml

# Run all parts and immediately analyse the log with an LLM
export LLM_API_KEY=your-key-here
export LLM_BASE_URL=https://api.openai.com/v1
export LLM_MODEL=gpt-4o
python jiopc_agent.py --config jiopc-agent.yaml --analyse
```

The agent prints progress to the terminal and exits with code `0` if all required tests pass or `1` if any test fails.

---

## 4. Running the Agent

### Run all three parts (default)

```bash
python jiopc_agent.py --config jiopc-agent.yaml
```

### Run specific parts

```bash
# Part A only — web app reachability and UI element checks
python jiopc_agent.py --config jiopc-agent.yaml --part A

# Part B only — native app health
python jiopc_agent.py --config jiopc-agent.yaml --part B

# Part C only — desktop and start-menu presence
python jiopc_agent.py --config jiopc-agent.yaml --part C

# Any combination
python jiopc_agent.py --config jiopc-agent.yaml --part A C
```

### Run all parts and trigger LLM analysis immediately

```bash
python jiopc_agent.py --config jiopc-agent.yaml --analyse
```

This is equivalent to running the agent and then running `analyse.py` against the resulting log in one step.

### Run LLM analysis on an existing log

```bash
python analyse.py \
  --log ~/.local/share/jiopc/agent/test_run_2026-07-04T12-59-33.log \
  --config jiopc-agent.yaml
```

### Run the offline summary (no API key needed)

```bash
python offline_summary.py \
  --log ~/.local/share/jiopc/agent/test_run_2026-07-04T12-59-33.log
```

This produces a colour-coded terminal report (pass rate, average latency, anomaly list, and regression check against the previous run) without making any external API calls.

### CLI reference

| Flag | Type | Description |
|---|---|---|
| `--config` | path | Path to the YAML configuration file. Default: `jiopc-agent.yaml` |
| `--part` / `-p` | A, B, C (one or more) | Run only the specified parts. Omit to run all parts in the order defined by `agent.execution_order` in the YAML |
| `--analyse` | flag | After the test run completes, call `analyse.py` to trigger LLM analysis |

### Exit codes

| Code | Meaning |
|---|---|
| `0` | All required tests passed (BLOCKED results are treated as inconclusive, not failures) |
| `1` | At least one FAIL, DEGRADED, MISSING, or MISPLACED result was recorded |

---

## 5. Configuring the LLM Analysis Layer

The analysis script is model-agnostic. It sends an OpenAI-compatible Chat Completions request to any provider you configure via environment variables. No API key is baked into the source.

### Environment variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `LLM_API_KEY` | Yes | — | Bearer token for the LLM API |
| `LLM_BASE_URL` | No | `https://api.openai.com/v1` | Base URL of the OpenAI-compatible endpoint |
| `LLM_MODEL` | No | `gpt-4o` | Model identifier passed in the request body |
| `LLM_TIMEOUT_S` | No | `60` | Request timeout in seconds (increase for local Ollama inference) |
| `LLM_MAX_TOKENS` | No | `3000` | Maximum tokens in the LLM response |

These can be set in the shell or in a `.env` file in the project root, which `analyse.py` loads automatically via `python-dotenv`.

### Example: OpenAI

```bash
export LLM_BASE_URL=https://api.openai.com/v1
export LLM_MODEL=gpt-4o
export LLM_API_KEY=sk-...
```

### Example: Groq

```bash
export LLM_BASE_URL=https://api.groq.com/openai/v1
export LLM_MODEL=llama-3.1-70b-versatile
export LLM_API_KEY=gsk_...
```

### Example: Google Gemini (OpenAI-compatible layer)

```bash
export LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
export LLM_MODEL=gemini-2.0-flash
export LLM_API_KEY=AIza...
```

### Example: Local Ollama

```bash
export LLM_BASE_URL=http://localhost:11434/v1
export LLM_MODEL=llama3.1
export LLM_API_KEY=ollama        # any non-empty string
export LLM_TIMEOUT_S=120         # local inference can be slow
```

### What the LLM receives

`analyse.py` does not send the raw log to the LLM. It first compresses the log to a compact JSON payload containing only anomalous records (FAIL, BLOCKED, DEGRADED, MISSING, MISPLACED) plus the summary block. PASS records are dropped. This keeps token usage low regardless of how many tests pass.

### What the LLM produces

The LLM is instructed to return a four-section Markdown report:

1. **Executive Summary** — total tests, pass count, anomaly breakdown, overall safety-to-promote assessment
2. **Anomalies & Failures** — grouped by Part A / Part B / Part C, one bullet per anomalous test with root-cause hypothesis
3. **Patterns & Correlations** — cross-cutting trends such as shared domains, shared `.desktop` categories, or latency outliers
4. **Recommendation** — a single bold `PROMOTE` or `HOLD` line with a one-sentence rationale

### Offline fallback

If no API key is available, run `offline_summary.py` instead. It produces a colour-coded terminal report covering pass rate, average latency, anomaly list, and a regression check against the previous run — without a PROMOTE / HOLD recommendation.

---

## 6. Understanding the Log

### Location

Logs are written to `~/.local/share/jiopc/agent/` and are never written anywhere outside user space. Each run produces one file named `test_run_<timestamp>.log`, for example:

```
~/.local/share/jiopc/agent/test_run_2026-07-04T12-59-33.log
```

Log files persist across session restarts.

### Format

The log is newline-delimited JSON (JSONL). Each line is one independently parseable JSON object. The file ends with a machine-readable summary block.

### Test record fields

```json
{
  "timestamp": "2026-07-04T12:59:41.047574",
  "component": "PART_A",
  "test_name": "Wikipedia",
  "result": "PASS",
  "duration_ms": 1829,
  "detail": "Reachability, timing, and DOM structure verified."
}
```

| Field | Type | Description |
|---|---|---|
| `timestamp` | ISO-8601 string | Wall-clock time when the result was recorded |
| `component` | string | `PART_A`, `PART_B`, or `PART_C` |
| `test_name` | string | The `name` field from the YAML test case |
| `result` | string | See status codes table below |
| `duration_ms` | integer | For Part A: DOMContentLoaded latency. For Part B: total test duration including the T+5s health wait. For Part C: metadata lookup time |
| `detail` | string | One-line human-readable explanation of the result |

### Status codes

Status codes are component-scoped. Do not compare codes across parts.

| Component | Code | Meaning |
|---|---|---|
| Part A | `PASS` | Page loaded, latency within threshold, all expected UI elements found |
| Part A | `FAIL` | HTTP 4xx/5xx, navigation timeout, browser crash, or expected UI elements missing after 5s |
| Part A | `BLOCKED` | CAPTCHA, "are you human" challenge, or 403 response — inconclusive, not a confirmed defect |
| Part B | `PASS` | Process appeared within timeout and remained alive through the T+5s health check |
| Part B | `FAIL` | Process did not appear within the configured `launch_timeout_s` |
| Part B | `DEGRADED` | Process appeared but exited before the T+5s health check completed — stability concern |
| Part C | `PASS` | `.desktop` file found; shortcut is in the correct desktop folder and correct start-menu category |
| Part C | `MISSING` | No `.desktop` file found anywhere on the system — the application may not be installed |
| Part C | `MISPLACED` | `.desktop` file found, but the shortcut is in the wrong desktop folder or wrong start-menu category |

**BLOCKED in the summary:** The summary block counts BLOCKED as a pass. BLOCKED means the automated agent could not verify the page — it does not confirm the page is broken. The LLM analysis layer is instructed to treat BLOCKED and FAIL differently.

### Part B detail field

For Part B, the `detail` field contains launch latency, corrected latency, and the T+5s health snapshot:

```
"Launch latency: 670ms (corrected: 655ms, poll overhead subtracted: 14.7ms). Healthy at T+5s. CPU: 31.2%, RAM: 319.5 MB."
```

For fast-launching apps that appear before the first 500ms poll cycle completes:

```
"Launch latency: <15ms (sub-poll-resolution; process appeared before first 500ms poll cycle). Healthy at T+5s. CPU: 3.5%, RAM: 51.3 MB."
```

The corrected latency subtracts the agent's own measured polling overhead (calibrated once at startup) to give the net application launch time attributable to the app itself.

### Summary block

The final line of every log is a summary block:

```json
{
  "summary": true,
  "timestamp": "2026-07-04T12:59:33.846324",
  "metrics": {
    "total": 25,
    "pass": 24,
    "fail": 1,
    "components": {
      "PART_A": {"total": 3, "fail": 1},
      "PART_B": {"total": 7, "fail": 0},
      "PART_C": {"total": 15, "fail": 0}
    }
  }
}
```

The summary block is fsynced to disk before the agent exits, so it is always present on a clean run. If the summary block is absent, the log was truncated (e.g. by a SIGKILL during the run).

### Reading the log manually

```bash
# Pretty-print all records
cat ~/.local/share/jiopc/agent/test_run_*.log | python3 -m json.tool --no-ensure-ascii

# Show only anomalies
grep -v '"result": "PASS"' ~/.local/share/jiopc/agent/test_run_*.log | python3 -m json.tool --no-ensure-ascii

# Show the summary block
tail -1 ~/.local/share/jiopc/agent/test_run_*.log | python3 -m json.tool
```

---

## 7. Trend Analysis

After every run, the agent automatically appends the run's summary metrics to `~/.local/share/jiopc/agent/run_history.json`. A rolling window of the last 20 runs is kept; older entries are discarded automatically. This file is local-only and is not committed to source control.

`offline_summary.py` reads `run_history.json` to perform a regression check: it compares the current run's per-component failure counts against the previous run and flags any part where failures increased.

```bash
python offline_summary.py --log ~/.local/share/jiopc/agent/test_run_2026-07-04T12-59-33.log
```

**Example regression output:**

```
[TREND ANALYSIS]
⚠  PART_A: failures increased 0 → 1 vs 2026-07-03T14:57:09
```

**Example clean output:**

```
[TREND ANALYSIS]
✔ No regressions vs 2026-07-03T14:57:09.
```

If `run_history.json` does not yet exist (first run), or contains only one entry (nothing to compare against), the trend section prints an informational message and skips the check gracefully.

---

## 8. CI / CD Integration

A GitHub Actions workflow (`.github/workflows/ci.yml`) runs on every push and pull request. It does not execute the full agent (which requires a desktop session), but it validates that the codebase is always in a shippable state:

1. **Python syntax check** — all six source files are checked with `pyflakes`
2. **YAML validation** — `jiopc-agent.yaml` is parsed and verified to contain all four required top-level keys (`agent`, `part_a_web_apps`, `part_b_health`, `part_c_presence`)
3. **Import smoke test** — all four public modules (`jiopc_agent`, `website`, `health`, `presence`) are imported to catch missing dependencies or broken `__init__` paths

The workflow runs on `ubuntu-latest` with Python 3.11 and only requires `pyflakes` and `pyyaml` — no Playwright or desktop environment needed.

---

## 9. Project Structure

```
jiopc-testing-agent/
│
├── jiopc_agent.py          # Entry point — runner core and orchestration
├── analyse.py              # LLM analysis layer (post-run, optional)
├── offline_summary.py      # Offline terminal report + trend analysis (no API key needed)
├── jiopc-agent.yaml        # Test case definitions and agent configuration
│
├── src/
│   └── monitor/
│       ├── website.py      # Part A — web app testing (Playwright)
│       ├── health.py       # Part B — native app health (psutil + subprocess)
│       └── presence.py     # Part C — desktop presence (PyXDG)
│
├── prompts/
│   └── analyse_log.txt     # LLM prompt template (the {{LOG_CONTENT}} placeholder
│                           # is replaced at runtime with compressed telemetry)
│
├── samples/
│   ├── test_run_2026-07-03T14-57-09.log   # Sample log from a real VM run
│   ├── test_run_2026-07-04T12-59-33.log   # Second sample log (regression comparison)
│   └── llm_analysis_output.txt            # Corresponding LLM analysis output
│
├── .github/
│   └── workflows/
│       └── ci.yml          # GitHub Actions: lint, YAML validation, import smoke test
│
├── design.md               # Architecture, YAML schema, technology choices
├── benchmark_report.md     # CPU, RAM, timing, and overhead measurements
├── README.md               # This file
└── requirements.txt        # Pinned Python dependencies
```

> **Runtime-generated, not committed:**
> `~/.local/share/jiopc/agent/test_run_<timestamp>.log` — structured JSONL test output  
> `~/.local/share/jiopc/agent/run_history.json` — rolling 20-run summary history for trend analysis

### Key configuration file: `jiopc-agent.yaml`

The YAML file drives the entire agent. No test case names, URLs, file paths, or thresholds are hardcoded in Python. The YAML schema is documented in full in `design.md` Section 7. The key top-level keys are:

| Key | Purpose |
|---|---|
| `agent` | Log directory, LLM prompt path, execution order, Part B cooldown |
| `part_a_web_apps` | List of web app test cases (URL, elements, latency threshold, bot-detection flag) |
| `part_b_health` | List of native app test cases (desktop file, process name, launch timeout) |
| `part_c_presence` | List of presence test cases (expected desktop folder and start-menu category) |

---

## 10. Performance Targets

The following targets are defined by the challenge. Measured figures are from a real run on the standard hardware profile (Ubuntu 24.04 + LxQt, 4 vCPU @ 2.45 GHz, 8 GB RAM).

| Metric | Target | Measured |
|---|---|---|
| Full run duration (all 3 parts, 25 tests) | < 5 minutes | ~86 seconds |
| Agent CPU sustained | < 20% of a single vCPU | p50: 0.0%, p95: 10.7% |
| Agent RAM footprint | < 150 MB | p50: 35.5 MB, p95: 35.5 MB |
| Part C standalone duration | < 30 seconds | ~100 ms |
| Part B polling overhead | Documented | 14.7 ms / iteration |

The agent's RAM figure reflects the Python orchestrator process only (VmRSS via `psutil.Process(os.getpid())`), excluding the Chromium subprocess used during Part A.

---

## 11. Constraints

These constraints apply at runtime and are enforced by design:

- **No root required.** All checks are read-only or user-space operations.
- **No system modifications.** The agent does not install packages, write outside `~/.local/`, or alter any system file during a run.
- **All output in user space.** Logs are written exclusively to `~/.local/share/jiopc/agent/`. Nothing is written to `/tmp` or any system path.
- **Headless browser.** Playwright Chromium runs headless during Part A. No browser window is visible.
- **No CAPTCHA solving.** Bot-detection pages are logged as BLOCKED and skipped. No bypass is attempted.
- **Clean process state after Part B.** Every application launched during Part B is terminated with SIGTERM → SIGKILL and an orphan sweep before the agent exits. No launched application remains running after the run completes.
- **Clean environment assumed.** The agent is designed for a freshly patched OS image with no user customisations. Running it on a machine with applications already open may affect Part B telemetry readings.
