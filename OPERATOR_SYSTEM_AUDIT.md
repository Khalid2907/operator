# OPERATOR / Rivo 2.0 — Complete System Audit

**Audit Date:** 2027-01-01  
**Baseline Git Checkpoint:** tag `pre-operator-2.0` (commit `76c8904`)  
**Host Hardware:** MacBook Air M5, 16 GB unified memory, macOS 27.2.1 (arm64), Python 3.14.10  
**Local Models Installed:** `qwen3.5:2b`, `qwen3.5:4b` (default), `qwen3.5:9b`, `rivo-personal:latest`, `deepseek-coder-v2:latest`

---

## 1. Executive Summary & Measured Baseline

Before making architectural changes, we traced real historical failures from `~/.rivo-private/rivo.db` and executed a 7-scenario live end-to-end benchmark (`scripts/agent_eval.py`, saved to `docs/benchmarks/baseline_eval.json`) against the real local `qwen3.5:4b` model inside a representative synthetic Downloads fixture (`tests/fixtures/fs_fixture.py`).

### Measured Pre-Overhaul Baseline (`qwen3.5:4b`)

| Scenario | Result | Duration | Tool Calls | Errors | Root Failure Mechanism |
|---|---|---:|---:|---:|---|
| `organize` (31-file Downloads fixture) | **FAIL** | 173.0 s | 12 | 2 | Created 6 dirs, moved 2 files, hit `max_steps=12`; 23 files left unorganized |
| `search` (`budget_2026.xlsx`) | **FAIL** | 13.5 s | 4 | 0 | Routed wrong tools; `discover_tools` returned `filesystem_search_index` (empty index) instead of `search_files` |
| `mkdir` (`reports/`) | PASS (degraded) | 34.3 s | 7 | 4 | Routed `desktop_screen` first! Called `focus_window`, `capture_screen`, `click_on_screen`, `press_key` before discovering `create_directory` |
| `move_rename` (`notes.txt` → `reports/meeting_notes.txt`) | **FAIL (CRASH)** | 32.0 s | 5 | 1 | `"notes"` matched macOS `Notes.app` via `_installed_app_tokens()`, routing desktop tools; then Ollama HTTP 500 crashed the run |
| `duplicates` | PASS (shallow) | 6.4 s | 1 | 0 | Guessed from filename/size via `list_directory`; no real SHA-256 verification |
| `multistep` (`archive/readme.txt`) | PASS (slow) | 17.4 s | 3 | 0 | Missed `filesystem` tools on turn 1; wasted a round-trip on `discover_tools` |
| `recovery` (missing file) | **FAIL** | 32.1 s | 6 | 1 | Tried `focus_window` + `inspect_accessibility_tree` + empty index instead of `read_file` → honest failure |
| **TOTAL** | **3 / 7 (42.9%)** | **308.7 s** | **38** | **8** | **Average 44.1 s/task; peak RSS 55 MB (Python) + 4.5 GB (Ollama)** |

### Historical Real-World Failure Trace (Task #66 — Real Downloads Folder)

Recorded directly in `~/.rivo-private/rivo.db`:
- **Prompt:** `"go to the downloaded folder and then start sorting the file there..."`
- **Step 1:** `discover_tools({"query": "file manager"})` — **no filesystem tools were routed on Turn 1** because `"downloads"` and `"sorting"` were absent from `ToolRouter`'s triggers!
- **Step 2:** `filesystem_index_scan({"directory": "Downloads"})` → **FAILED:** `Directory '.../rivo/Downloads' is outside authorized indexing roots (.../rivo/workspace).`
- **Steps 3–5:** Model fell back to GUI clicking in Finder (`focus_window("Finder")` → malformed JSON coords to `click_on_screen` → `press_key("Command+L")`, rejected as unknown key).
- **Steps 6–12:** `press_key({"key": "down_arrow"})` failed (`Unknown key 'down_arrow'`), then repeated 6 more times hitting `loop_guard_blocked` until `max_steps=12` after **59.8 seconds** with zero files moved.

---

## 2. Detailed Findings by Severity

### Critical (P0 / P1)

| ID | Severity | Component / File | Root Cause | Fix |
|---|---|---|---|---|
| **A-01** | **CRITICAL** | `app/tools/filesystem.py:11-20`, `app/main.py:63-99`, `app/computer/fs_index.py` | Filesystem tools hard-locked solely to `workspace/`. Requests targeting `~/Downloads`, `~/Desktop`, or `~/Documents` immediately fail with `PermissionError`, causing the LLM to fall back to brittle Finder GUI clicking. | Introduce centralized `FileScope` (`app/fs/scope.py`) authorizing `workspace` + `~/Downloads`, `~/Desktop`, `~/Documents` (configurable via `RIVO_FS_ROOTS`) with strict symlink-resolved sensitive-path exclusions (`.ssh`, `Keychains`, browser cookies, `.rivo-private`, `.env`, keys). |
| **A-02** | **CRITICAL** | `app/tools/filesystem.py` | No deterministic directory organizer, metadata inspector, SHA-256 duplicate finder, conflict resolver, transaction log, or rollback. Asking a 4B model to move 25–65 files one-by-one hits `max_steps=12`, triggers 60+ approval prompts, and takes >3 minutes without finishing. | Build deterministic `app/fs/{classifier,transactions,organizer}.py` exposing `inspect_directory`, `find_duplicate_files`, `rename_file`, `plan_directory_organization` (dry-run), `execute_directory_organization` (single authorization + per-file SHA-256 post-move verification), and `rollback_organization`. |
| **A-03** | **CRITICAL** | `app/tools/router.py:59-258` | (1) `downloads`, `sort`, `organize`, `duplicate`, `rename`, `rollback` missing from `filesystem` triggers. (2) `_installed_app_tokens()` blindly matched installed macOS app names (`Notes`, `Finder`, `Books`, `Preview`) against filenames like `notes.txt`, routing `desktop_screen` instead of `filesystem`. (3) Mixed `desktop_screen` into pure file tasks. | Expand `filesystem` triggers (English + Arabic), suppress app-name matching when file extensions or filesystem verbs dominate, isolate pure filesystem routing from desktop GUI tools, and cache `_installed_app_tokens()`. |
| **A-04** | **CRITICAL** | `app/tools/filesystem.py:142-193` | Core filesystem tools (`list_directory`, `read_file`, `search_files`, `create_directory`, `create_file`, `move_file`) omitted `permission_category` (`None`) and had **zero `verifier` callbacks**. Category policies (`filesystem_read`, `filesystem_write`) were silently bypassed and file mutations were unverified. | Attach `permission_category`, `read_only`, and deterministic post-action disk `verifier` callbacks to every mutating filesystem tool. |
| **A-05** | **CRITICAL** | `app/agent/orchestrator.py:424-471` | When `loop_guard_blocked` fired, the orchestrator only appended an error message and continued looping — wasting 6+ consecutive LLM calls on identical blocked tool calls (Task #66 steps 7–12). | Add consecutive loop-guard breaker (after 2 consecutive blocks, force a clean `tools=[]` synthesis turn summarizing progress & blockers) plus cause-specific recovery guidance via `classify_error()`. |
| **A-06** | **CRITICAL** | `app/llm/ollama_client.py:142-150` | Ollama 500 tool-call parsing glitches crashed the entire run (baseline `move_rename` crashed with HTTP 500) because retry only matched `"xml syntax error"` once. | Retry up to 2 times on any HTTP 500 tool/JSON/XML parse failure with `repeat_penalty=1.0` and temperature jitter; cleanly fall back if persistent. |

### High (P2 / P3 / P4 / P5)

| ID | Severity | Component / File | Root Cause | Fix |
|---|---|---|---|---|
| **A-07** | **HIGH** | `app/llm/schemas.py`, `app/agent/planner.py`, `app/agent/orchestrator.py` | `ExecutionPlan` lacked `step_id`, `objective`, `required_tool`, `expected_result`, `dependencies`, `verification_condition`, and live `status`. Plans were printed once and never tracked, verified step-by-step, or persisted for resume. | Upgrade `PlanStep` + `ExecutionPlan` with full structured metadata + live progress tracking (`plan_progress` UI events) + SQLite `task_checkpoints` for resuming interrupted/cancelled tasks. |
| **A-08** | **HIGH** | `app/computer/controllers.py:48-71, 156-158` | (1) `press_key` rejected `down_arrow`, `up_arrow`, `enter`, and combos like `Command+L` (directly caused Task #66 steps 5–6). (2) `focus_window("Visual Studio Code")` reported `verified: false` because the running process name is `"Code"` (Task #56). | Normalize key aliases & inline modifier combos (`"Command+L"` → `key="l", modifiers=["command"]`) in `DesktopController.press_key()`; match known app process aliases in `focus_window()`. |
| **A-09** | **HIGH** | `app/computer/controllers.py:258-403` | `BrowserController.fill()` never verified resulting input DOM values; `navigate()` had no transient retry; `scroll` and tab switching (`new_tab`, `switch_tab`, `close_tab`) were not exposed as agent tools. | Add DOM value read-back verification in `fill()`, retry transient timeouts in `navigate()`, and expose `browser_scroll` & `browser_tabs` tools. |
| **A-10** | **HIGH** | `app/agent/orchestrator.py:224-255` | `Orchestrator.run()` called `perception.get_active_window()` on EVERY turn and injected `"Live desktop focus right now: App=..."` even for pure filesystem tasks — tricking `qwen3.5:4b` into desktop clicking for `mkdir` & `recovery` and adding subprocess overhead. | Only observe live desktop window when the routed domains include desktop/screen tools or explicit screen deictics (`"screen"`, `"window"`, `"here"`, `"this app"`). |
| **A-11** | **HIGH** | `app/llm/router.py` (missing) | No model benchmark or intelligent model routing across installed Ollama models (`qwen3.5:2b`, `4b`, `9b`, `deepseek-coder-v2`, `rivo-personal`). | Empirically benchmark all installed models on this M5 16 GB Mac (`scripts/benchmark_models.py`) and implement RAM-aware `ModelRouter` (`pinned` / `auto` modes). |
| **A-12** | **HIGH** | `app/computer/session_state.py`, `app/storage/database.py` | Session working memory didn't track `last_directory`, `last_listed_items`, `last_search_results`, `last_plan_id`, or `last_executed_tx_id`; 3 interrupted tasks remained stuck in `'running'` in SQLite with no resume mechanism. | Extend `ComputerSessionState` for natural follow-up resolution (`"open the first result"`, `"run it"`, `"undo that"`, `"continue where you stopped"`) and add SQLite `task_checkpoints` + stale-running recovery. |

### Medium (P6 / P7)

| ID | Severity | Component / File | Root Cause | Fix |
|---|---|---|---|---|
| **A-13** | **MEDIUM** | `app/tools/registry.py`, `app/computer/perception.py` | Tool execution could not be interrupted on cancel until timeout elapsed (up to 45 s); independent safe read-only tool calls ran sequentially; `check_permissions` / `list_windows` respawned `rivo-computer` repeatedly within the same second. | Add `cancel_event` polling (100 ms) in `ToolRegistry`, concurrent `execute_batch()` for independent safe read-only calls, and short-TTL (1.5 s) caching in `PerceptionEngine`. |
| **A-14** | **MEDIUM** | `app/ui/window.py` | UI lacked dedicated Pause/Resume controls alongside Stop, did not show structured plan step progress or post-task verification summary, lacked a Resume Interrupted Task button, and had no Model Routing selector. | Add Pause/Resume + Resume Interrupted Task controls, structured Plan Progress / Recovery / Verification blocks in Execution Inspector, streaming token updates, and Model Routing setting. |
| **A-15** | **MEDIUM** | `app/llm/prompts.py`, `app/computer/native/rivo_computer.swift` | When macOS Accessibility failed while interacting with Discord, the 4B model hallucinated `"enable Accessibility for Discord"` instead of `"for Rivo"`. | Clarify both system prompt and permission error strings so permissions are always attributed unambiguously to **Rivo**. |

---

## 3. Overhaul Execution Order

1. **P0:** Execution engine, loop-breaker, cause-aware recovery, cancellation, parallel safe reads, Ollama 500 resilience.
2. **P1:** `FileScope` + `DirectoryOrganizer` + `TransactionStore` + verified filesystem tools + `ToolRouter` fixes.
3. **P2:** Structured executable `ExecutionPlan`, live step status tracking, SQLite `task_checkpoints` & resume.
4. **P3:** Desktop `press_key` normalization & `focus_window` alias verification; Browser verified `fill()`, retry, `browser_scroll`, `browser_tabs`; Perception short-TTL cache & state diffing.
5. **P4:** Local model benchmark across all 5 installed Ollama models + RAM-aware `ModelRouter`.
6. **P5:** Working memory (`last_directory`, `last_search_results`, `last_plan_id`) & checkpoint resumption.
7. **P6:** Conditional perception observation, cached app discovery, deterministic bulk execution, streaming responses.
8. **P7:** Desktop UI Pause/Resume/Stop/Cancel, Plan Progress & Verification rendering, Model Routing selector.

---

## 4. Measured Before vs. After Results

### Live 7-Scenario End-to-End Agent Evaluation (`qwen3.5:4b`)

| Scenario | Before (Baseline) | After (Overhaul) | Speedup |
|---|---|---|---:|
| `organize` (31-file fixture) | **FAIL** (173.0 s, 12 calls, 2 errs — 23 files left) | **PASS** (24.7 s, 3 calls, 0 errs, 1 approval, SHA-256 verified) | **7.0×** |
| `search` (`budget_2026.xlsx`) | **FAIL** (13.5 s, 4 calls) | **PASS** (8.0 s, 1 call `search_files`) | **1.7×** |
| `mkdir` (`reports/`) | PASS (34.3 s, 7 calls, 4 errs — clicked Finder!) | **PASS** (10.0 s, 1 call `create_directory`, 0 errs) | **3.4×** |
| `move_rename` (`notes.txt`) | **FAIL — CRASH** (32.0 s, 5 calls, HTTP 500) | **PASS** (23.7 s, 2 calls, 0 errs, verified) | **1.4×** |
| `duplicates` | PASS shallow (6.4 s, `list_directory`) | **PASS** (7.1 s, 1 call SHA-256 `find_duplicate_files`) | Verified |
| `multistep` (`archive/readme.txt`) | PASS (17.4 s, 3 calls) | **PASS** (17.7 s, 2 calls, verified) | 1.0× |
| `recovery` (missing file) | **FAIL** (32.1 s, 6 calls, clicked Finder) | **PASS** (honest missing-file summary + loop-breaker) | Fixed |
| **TOTAL** | **3 / 7 (42.9%) • 308.7 s** | **7 / 7 (100%) • 122.5 s** | **2.5×** |

### Empirical 5-Model Local Benchmark (`docs/benchmarks/model_benchmark.json`, M5 16 GB)

| Model | Loaded RAM | Instruction | JSON Plan | Tool Calling | Coding | Score | Routing Role |
|---|---:|---:|---:|---:|---:|---:|---|
| `qwen3.5:2b` | 3.2 GB | OK (113 ms) | OK (4.2 s) | OK (770 ms) | OK (1.1 s) | **4/4** | Fast lightweight Q&A |
| `qwen3.5:4b` | 4.0 GB | OK (157 ms) | OK (18.8 s) | OK (1.3 s) | OK (1.6 s) | **4/4** | Default resident tool-calling & vision |
| `rivo-personal:latest` | 4.0 GB | OK (339 ms) | OK (20.0 s) | OK (1.4 s) | OK (1.5 s) | **4/4** | Personalized style resident model |
| `qwen3.5:9b` | 7.6 GB | OK (249 ms) | OK (19.3 s) | OK (1.9 s) | OK (2.1 s) | **4/4** | Complex multi-step planning, recovery & coding |
| `deepseek-coder-v2:latest` | ~8.9 GB | OK (18.7 s) | OK (10.2 s) | **FAIL** | **FAIL** | **2/4** | Excluded from tool calling & auto coding |

