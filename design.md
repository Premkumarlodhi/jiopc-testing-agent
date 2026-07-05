# JioPC Automated Testing Agent — Design Document

**Challenge:** Challenge 02 — Automated Testing Agent  
**Platform:** JioPC (Ubuntu 24.04 + LxQt, 4 vCPU @ 2.45 GHz, 8 GB RAM, no GPU)  
**Language:** Python 3.11+

---

## 1. High-Level Architecture

The agent is a single Python process triggered manually from the terminal. It has no daemon, no background service, and no persistent state between runs. The entry point is `jiopc_agent.py`, which orchestrates three independent testing modules and a shared runner core.

```
jiopc_agent.py (AgentRunner + PerfSampler)
│
├── src/monitor/website.py   →  Part A: Web App Testing
├── src/monitor/health.py    →  Part B: Native App Health
└── src/monitor/presence.py  →  Part C: Desktop App Presence
│
└── Post-run (optional)
    ├── analyse.py           →  LLM-powered log analysis
    └── offline_summary.py   →  Offline fallback (no API key needed)
```

The runner reads `jiopc-agent.yaml` at startup, initialises a timestamped log file, spawns a background `PerfSampler` thread to measure its own CPU and RAM overhead, executes the requested parts in order, writes a machine-readable summary block to the log, then exits with code `0` (all required tests passed) or `1` (at least one failure).

---

## 2. Runner Core

### 2.1 AgentRunner

`AgentRunner` owns configuration loading, logging, and the running totals used in the final summary block.

**Configuration loading** uses `yaml.safe_load` with an immediate `sys.exit(1)` on any parse error or empty file — the agent should never silently continue with a partial config.

**Log format** is newline-delimited JSON (JSONL). Each test case produces one JSON record:

```json
{
  "timestamp": "ISO-8601",
  "component": "PART_A | PART_B | PART_C",
  "test_name": "string",
  "result": "PASS | FAIL | BLOCKED | DEGRADED | MISSING | MISPLACED",
  "duration_ms": 1234,
  "detail": "one-line human-readable explanation"
}
```

A machine-readable summary block is appended at EOF:

```json
{
  "summary": true,
  "timestamp": "ISO-8601",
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

**BLOCKED is treated as pass in the stats.** A BLOCKED result means the automated agent was prevented from verifying the page — it is inconclusive, not a confirmed defect. The LLM analysis layer is explicitly instructed to distinguish BLOCKED from FAIL and weight them differently.

**fsync strategy:** `os.fsync()` is called only once, in `write_summary()`, not per-record. The per-record flush (`f.flush()`) is sufficient to drain the OS buffer during normal operation. The load-bearing sync is the summary write, because a crash between the last test record and the summary would make a clean run appear truncated to `analyse.py`. Over-engineering per-record fsync adds latency with no reliability benefit for the records themselves.

**Execution order** is read from `agent.execution_order` in the YAML, so the default A → B → C sequence can be changed without touching Python code.

**Missing YAML key handling:** a missing `part_a_web_apps`, `part_b_health`, or `part_c_presence` key prints a named `WARNING:` to stderr and skips that part rather than crashing or silently producing a false-clean run.

### 2.2 PerfSampler

`PerfSampler` is a daemon thread that samples the agent's own `cpu_percent()` and RSS every 2 seconds throughout the run. It produces p50 and p95 figures reported at exit.

The first call to `psutil.cpu_percent(interval=None)` always returns `0.0` — it is called once in `start()` to prime the baseline so that the first real sample in the thread loop is accurate.

The thread is marked `daemon=True` so it does not block the process from exiting if something goes wrong in the main thread.

---

## 3. Part A — Web App Testing (`website.py`)

### 3.1 Browser Lifecycle

A single Chromium instance is shared across all Part A test cases and lives for the duration of the Part A run. A fresh `BrowserContext` and `Page` are created per URL and closed immediately after — this gives per-URL isolation (cookies, storage, service workers) without the overhead of relaunching the browser for every test.

The browser is started in `execute_part_a()` before the test loop and torn down in a `finally` block, so the browser always closes even if an individual `evaluate()` call raises.

### 3.2 Wait Strategy

`page.goto()` uses `wait_until="domcontentloaded"` rather than `networkidle`. Streaming platforms (JioCinema) and SPAs with WebSocket or polling connections never reach `networkidle` — they would time out at 15 seconds regardless of whether the page rendered correctly. `domcontentloaded` fires as soon as the HTML document is parsed and the initial DOM is available. UI element readiness is then established by the per-element `wait_for(state="visible", timeout=5000)` calls, which are the real readiness gate.

Heavy assets (images, media, fonts) are blocked via `page.route()` to keep latency measurements free of network noise unrelated to the application's interactive readiness.

### 3.3 Evaluation Order

The evaluation sequence within `evaluate()` is deliberate:

1. Navigate and capture DOMContentLoaded latency.
2. Check HTTP status (403 → BLOCKED or FAIL depending on `expected_bot_detection`; 4xx/5xx → FAIL).
3. Scan the full page HTML for bot-detection signatures **before** checking the latency threshold.
4. Check latency threshold.
5. Check expected UI elements.

Steps 3 and 4 are in this order because a slow bot-challenge page (e.g. a Cloudflare JS challenge taking 6 seconds on a 5-second threshold) would previously be short-circuited as a latency FAIL, hiding the real root cause. Classifying first and gating second ensures BLOCKED always takes precedence over FAIL when both conditions are true.

### 3.4 BLOCKED vs. FAIL

| Result | Meaning | LLM treatment |
|---|---|---|
| `BLOCKED` | Page triggered CAPTCHA, "are you human" prompt, or returned 403 | Inconclusive; page may be healthy, bot check prevented verification |
| `FAIL` | HTTP 4xx/5xx, timeout, navigation crash, or missing UI elements | Confirmed defect |

`expected_bot_detection: true` in the YAML changes the BLOCKED detail message from "unexpected" to "expected outcome for this test case." It does not suppress the BLOCKED result — the LLM still sees it and can treat it as a known non-defect.

### 3.5 Agent Memory Reporting

`get_agent_memory()` returns the VmRSS of the Python orchestrator process only, via `psutil.Process(os.getpid())`. This excludes the Chromium subprocess, so it accurately reflects the agent's own footprint rather than the browser being tested.

---

## 4. Part B — Native App Health (`health.py`)

Part B is split into three sequential phases per test case.

### 4.1 Phase 2 — Static Verification (`verify_executable`)

Before any launch is attempted, the agent verifies that the .desktop file and its referenced binary both exist and are executable.

**Freedesktop field-code stripping:** The `Exec=` line often contains substitution markers (`%f`, `%F`, `%u`, `%U`, `%i`, `%c`, `%k`) that are meant to be replaced with file or URI arguments at launch time. Without stripping, these appear as literal tokens in the `argv` passed to `subprocess.Popen`, causing the launch to fail. All field codes are stripped before further processing.

**Flatpak detection:** `shutil.which('flatpak')` only confirms the launcher binary exists, not a specific app. When the resolved binary is `flatpak`, the agent extracts the app-id from the token list and runs `flatpak info <app-id>` to verify the specific app is registered. A generic path/executable check would always pass regardless of whether the app was actually installed.

**Return type:** `verify_executable` returns the full token list (`exec_tokens`), not just the binary path. `subprocess.Popen` needs the complete argument list for Flatpak and any app whose `Exec=` line contains arguments beyond the binary name.

**Process name truncation:** Linux truncates `/proc/<pid>/stat`'s `comm` field (which `psutil.name()` reads) to 15 characters. `_process_name_matches()` compares against the shorter of the two strings, truncated, so both directions are covered without requiring exact 16+ character matches to fail silently.

### 4.2 Phase 3 — Launch & Monitor (`launch_and_monitor`)

`subprocess.Popen` is called with `start_new_session=True`, which creates a new session and process group for the spawned app. This gives a clean PGID for later `os.killpg()` cleanup, regardless of the terminal session the agent is running in.

Process detection uses two strategies in sequence on each polling iteration:

**Fast path:** Check the direct process tree of the spawned PID using `psutil.Process(process.pid).children(recursive=True)`. This handles the common case where the app runs directly as the child process.

**Heuristic fallback:** Scan all processes filtered by the current UID and `create_time >= spawn_time - 0.5`. This catches double-forked daemons that detach from the original session. The `create_time` filter is critical — without it, a pre-existing process with the same name would be matched immediately, reporting a false PASS.

The polling loop sleeps 500ms between iterations. Apps that appear before the first sleep complete (fast-launching utilities like Galculator, QTerminal, Thunar) will show a sub-poll-resolution latency, reported as `< 15ms` rather than `0ms` to avoid confusion.

### 4.3 Phase 4 — Telemetry & Cleanup (`capture_telemetry_and_kill`)

At T+5 seconds after launch, the agent reads VmRSS and CPU% from the target process. If the process has already died, the result is `DEGRADED` rather than `FAIL` (it did launch successfully, it just did not remain stable).

Cleanup is unconditional (in a `finally` block):

1. **Standard cleanup:** `os.killpg(pgid, SIGTERM)` → sleep 3s → `os.killpg(pgid, SIGKILL)`. This handles the process group created by `start_new_session=True`.

2. **Orphan sweep:** Iterates all processes and kills any with `name == expected_process_name`, `uid == current_uid`, and `create_time >= spawn_time - 0.1`. This catches child processes that detached from the session and survived the PGID kill. The temporal fingerprint (`spawn_time`) ensures only processes born during this test case are touched.

### 4.4 Overhead Calibration

`_calibrate_poll_overhead()` is called once at `HealthChecker.__init__()`. It runs 5 iterations of the exact same psutil calls used inside `launch_and_monitor`'s loop body (excluding the 500ms sleep) and averages the wall time. This figure is reported alongside each corrected launch latency.

`corrected_latency_ms = max(0, latency_ms - round(poll_overhead_ms))`

The combined maximum overhead per launch is `poll_overhead_ms + 500ms` (one iteration's CPU cost plus one sleep cycle), reported at Part B startup.

### 4.5 Cooldown

A configurable cooldown (`agent.part_b_cooldown_s`, default 3s) is inserted between sequential test cases to allow the OS to reclaim memory and file descriptors from the previous app before the next one is launched. This prevents resource contention from causing false FAIL or DEGRADED results.

---

## 5. Part C — Desktop App Presence (`presence.py`)

Part C is a read-only file and metadata check. No application is launched.

### 5.1 Normalized Matching

All string comparisons use `_normalize()`, which strips everything except lowercase alphanumeric characters. This makes matching robust against differences in spacing, punctuation, and capitalisation between the YAML name and the `.desktop` file's `Name=` or `GenericName=` field.

For example, `"Thunar File Manager"` normalizes to `"thunarfilemanager"` and is correctly matched against a file named `thunar.desktop` with `Name=Thunar`.

### 5.2 Two-Directory Scan

`.desktop` files are scanned from both:
- `/usr/share/applications/` — system-wide installations
- `~/.local/share/applications/` — user-level installations (Flatpak apps often land here)

For each file, the agent first checks whether the normalized target appears in the filename, then falls back to checking the file's internal `Name=` and `GenericName=` fields via `PyXDG.DesktopEntry`. This two-step approach catches apps whose filename bears no resemblance to their display name.

### 5.3 MISSING vs. MISPLACED

| Result | Condition |
|---|---|
| `MISSING` | No `.desktop` file found in either application directory |
| `MISPLACED` | `.desktop` file found, but the desktop shortcut is in the wrong folder, or the `Categories=` field does not match the expected category |
| `PASS` | Both the desktop shortcut and the `Categories=` field match |

`MISSING` is the most severe result — the app is completely absent. `MISPLACED` means the file is present but the OS image is misconfigured for that app's placement. The LLM prompt is instructed to weight them accordingly.

Categories are matched as normalized substrings, so `expected: "AudioVideo"` matches a file with `Categories=Qt;KDE;AudioVideo;Player;` without requiring an exact list match.

---

## 6. LLM Analysis Layer

### 6.1 Telemetry Compression

`compress_telemetry_for_llm()` in `analyse.py` reads the JSONL log and produces a compact JSON payload containing only anomalous records (FAIL, BLOCKED, DEGRADED, MISSING, MISPLACED) plus the summary block. PASS records are dropped.

This keeps the LLM context window small regardless of how many tests pass, and avoids per-token cost for records that carry no diagnostic information. A `note` field is appended to the payload if more than 150 anomalies are present (truncation guard).

The function also detects the case where the log contains lines but none parse as JSON — this indicates a format mismatch (e.g. a plain-text log was accidentally passed) and fails loudly rather than sending an empty "no anomalies" payload that would produce a false PROMOTE recommendation.

### 6.2 Prompt Injection

The prompt file contains the literal placeholder `{{LOG_CONTENT}}`. Before the API call, `analyse.py` replaces this placeholder with the compressed telemetry JSON. If the placeholder is absent (e.g. the prompt file was edited and the marker was accidentally removed), the script aborts with a clear error rather than sending the unfilled template to the LLM.

### 6.3 Model-Agnostic Design

All LLM connection parameters are read from environment variables:

| Variable | Purpose | Default |
|---|---|---|
| `LLM_API_KEY` | Bearer token | (required) |
| `LLM_BASE_URL` | API base URL | `https://api.openai.com/v1` |
| `LLM_MODEL` | Model name | `gpt-4o` |
| `LLM_TIMEOUT_S` | Request timeout | `60` |
| `LLM_MAX_TOKENS` | Max response tokens | `3000` |

The payload uses the OpenAI Chat Completions schema, which is supported by OpenAI, Anthropic (via compatibility layer), Groq, Mistral, Gemini (`/v1beta/openai/`), and local Ollama instances.

### 6.4 Retry Logic

HTTP 429, 500, 502, 503, and 504 responses are retried up to 2 times. The `Retry-After` response header is honoured if present; otherwise an exponential backoff (`2 * attempt`) is used. This handles transient rate-limit and server-overload errors that would otherwise silently drop the analysis.

### 6.5 Offline Fallback

`offline_summary.py` provides a terminal-formatted report (pass rate, average latency, anomaly list) without requiring an API key. It reads the same JSONL log and is useful for quick triage in environments without internet access.

---

## 7. YAML Configuration Schema

The agent's behaviour is entirely driven by `jiopc-agent.yaml`. No test case names, URLs, file paths, or thresholds are hardcoded in Python.

### 7.1 `agent` block

```yaml
agent:
  log_dir: ~/.local/share/jiopc/agent/    # Output directory for log files
  llm_prompt_file: prompts/analyse_log.txt # Path to the LLM prompt template
  execution_order: ["A", "B", "C"]         # Part execution order (any subset/permutation)
  part_b_cooldown_s: 3                     # Seconds to wait between Part B test cases
```

| Key | Type | Required | Default |
|---|---|---|---|
| `log_dir` | string (path) | No | `~/.local/share/jiopc/agent/` |
| `llm_prompt_file` | string (path) | No | `prompts/analyse_log.txt` |
| `execution_order` | list of "A","B","C" | No | `["A", "B", "C"]` |
| `part_b_cooldown_s` | integer | No | `2` |

### 7.2 `part_a_web_apps` entries

```yaml
part_a_web_apps:
  - name: "JioSaavn"                   # Display name; used as test_name in the log
    url: "https://www.jiosaavn.com"    # URL to navigate to
    load_time_max_ms: 8000             # DOMContentLoaded latency threshold in ms
    expected_bot_detection: false      # true = BLOCKED is an expected/known outcome
    elements:                          # CSS selectors that must be visible after load
      - "nav"
      - "input[type=search]"
```

| Key | Type | Required | Notes |
|---|---|---|---|
| `name` | string | Yes | Used as `test_name` in the log |
| `url` | string | Yes | Full URL including scheme |
| `load_time_max_ms` | integer | Yes | DOMContentLoaded threshold |
| `expected_bot_detection` | boolean | Yes | Changes BLOCKED detail message; does not suppress result |
| `elements` | list of strings | No | CSS selectors; compound selectors (`"header, nav"`) are supported |

### 7.3 `part_b_health` entries

```yaml
part_b_health:
  - name: "QTerminal"
    desktop_file: "/usr/share/applications/qterminal.desktop"
    process_name: "qterminal"          # Must match the process's comm field (≤15 chars)
    launch_timeout_s: 10               # Max seconds to wait for process to appear
```

| Key | Type | Required | Notes |
|---|---|---|---|
| `name` | string | Yes | Display name |
| `desktop_file` | string (path) | Yes | Absolute or relative to the two standard directories |
| `process_name` | string | Yes | Compared against `/proc/stat` comm (Linux truncates to 15 chars) |
| `launch_timeout_s` | integer | Yes | Polling stops here regardless; result is FAIL if process not found |

### 7.4 `part_c_presence` entries

```yaml
part_c_presence:
  - name: "LibreOffice Writer"
    desktop_folder: "Productivity"     # Expected subfolder under ~/Desktop/
    start_menu_category: "Office"      # Expected substring in the Categories= field
```

| Key | Type | Required | Notes |
|---|---|---|---|
| `name` | string | Yes | Matched against filename, Name=, and GenericName= using normalized comparison |
| `desktop_folder` | string | Yes | Case-sensitive subfolder name under `~/Desktop/` |
| `start_menu_category` | string | Yes | Normalized substring match against Freedesktop `Categories=` |

---

## 8. Technology Choices & Justification

### Python 3.11+

Available by default on Ubuntu 24.04. Rich standard library and ecosystem for subprocess management, YAML parsing, HTTP, and filesystem introspection. No compilation step or runtime dependency conflicts with the target environment.

### Playwright + Chromium (Part A)

Playwright was chosen over Selenium for three reasons. First, it is headless by default with no additional configuration. Second, `page.wait_for()` provides a reliable element-level readiness gate that is more precise than Selenium's `WebDriverWait` for SPA rendering. Third, Playwright's context isolation model (one browser, many contexts) allows the agent to share a single Chromium instance across all Part A tests without cross-test contamination, keeping memory overhead low.

Selenium with Firefox is an equally valid approach; Playwright was selected primarily for the `wait_until="domcontentloaded"` + `wait_for(state="visible")` combination that cleanly separates navigation readiness from element readiness.

### psutil (Part B)

`psutil` provides cross-platform access to process tree traversal, VmRSS via `memory_info().rss`, CPU measurement, and process termination — all without requiring root. The alternative (`/proc` filesystem directly) would require more code, would be Linux-specific, and would not handle the Flatpak sandboxing cases where the app process may not be a direct child of the agent.

### PyXDG (Part C)

`xdg.DesktopEntry` parses `.desktop` files per the Freedesktop Desktop Entry Specification. Using a spec-compliant parser avoids subtle edge cases such as multi-value `Categories=` fields, escaped semicolons, and locale-specific `Name[lang]=` keys that a naive `grep` or `configparser` approach would mishandle.

### JSONL Log Format

Newline-delimited JSON was chosen over plain text or CSV for three reasons. Each record is independently parseable without loading the entire file — `analyse.py` can stream through a large log filtering anomalies without building an in-memory list of all records. The format is schema-flexible (any extra fields can be added without breaking existing parsers). And the summary block at EOF is a natural extension of the same format rather than requiring a separate file or a different parse mode.

### `requests` (LLM layer)

The `requests` library was used instead of the OpenAI Python SDK to avoid SDK version pinning. The Chat Completions API schema is stable and simple enough to construct manually, and using raw HTTP means the script works identically against OpenAI, Groq, Gemini's OpenAI-compatibility layer, local Ollama, or any future provider without SDK updates.

---

## 9. Performance Design

The agent is designed to stay well within the resource budget on the standard hardware profile (4 vCPU @ 2.45 GHz, 8 GB RAM).

**Part A** shares a single browser process and uses asset blocking to minimise the Chromium footprint during navigation. The agent's Python process stays under 35 MB RSS throughout Part A.

**Part B** launches one application at a time with a cooldown between tests. The polling loop sleeps 500ms per iteration, consuming negligible CPU between polls. CPU spikes from the launched application itself are not attributed to the agent.

**Part C** is entirely in-memory file metadata reads. The 15-app pass completes in under 100ms total.

The `PerfSampler` thread wakes every 2 seconds, reads two psutil values, and sleeps again. Its contribution to agent CPU is immeasurable.

---

## 10. Known Limitations

**CAPTCHA and bot detection.** The agent cannot solve CAPTCHAs or bypass bot-detection challenges. Pages that present such challenges are logged as BLOCKED. Manual verification is required to confirm whether the underlying page content is healthy.

**Display server requirement.** Playwright Chromium requires a running X11 or XWayland display server. The agent assumes the standard LxQt + X11 environment. Wayland-native sessions without XWayland support are not tested.

**Part B polling granularity.** Launch latency is quantized to approximately 500ms intervals. Apps that launch in under one poll cycle (common for lightweight utilities) report sub-poll-resolution latency (`< 15ms`). The true spawn-to-visible-process time for these apps is shorter than the measurement can resolve.

**Shared `soffice.bin` process name.** LibreOffice Writer and LibreOffice Calc both spawn a process named `soffice.bin`. The temporal fingerprint (`create_time >= spawn_time - 0.5`) in the detection and orphan sweep is what correctly isolates one test case's process from the other. If both tests were run without the cooldown, detection might match the wrong instance.

**Part C icon correctness.** The presence check verifies that `.desktop` files exist in the correct locations and have the correct `Categories=` metadata. It does not verify icon paths, icon file existence, or visual appearance of shortcuts.

**LLM analysis requires network access.** `analyse.py` requires a valid `LLM_API_KEY` and outbound HTTPS access. In air-gapped environments, `offline_summary.py` provides a degraded but functional alternative.

**No parallel execution.** Parts A, B, and C run sequentially. Parallel execution of Part A and Part C would be safe (neither modifies the system), but was not implemented to stay conservatively within the CPU budget and keep the implementation straightforward.

**Clean environment assumption.** The agent assumes a freshly patched OS image with no user customisations and no applications pre-running. If applications from the Part B test list are already running when the agent starts, the `create_time` filter in the heuristic fallback will correctly exclude them from detection — but their presence may consume memory that affects telemetry readings at T+5s.
