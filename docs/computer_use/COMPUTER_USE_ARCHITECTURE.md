# Rivo (OPERATOR) — Computer-Use Architecture

This document defines the implemented modular computer-use architecture integrated into Rivo v2.0 (expanding the existing Python + Ollama + SQLite + PySide6 stack without rewriting working modules).

---

## 1. High-Level System Architecture

```mermaid
flowchart TB
    UI["PySide6 Desktop UI / Floating Voice HUD / CLI"] --> ORCH["Agent Orchestrator (app/agent/orchestrator.py)"]
    ORCH --> MEM["Personal Memory Store & Contextual Retriever (app/memory/)"]
    ORCH --> SESS["Temporary Session State (app/computer/session_state.py)"]
    ORCH --> PLAN["Structured Planner (app/agent/planner.py)"]
    ORCH --> POL["Autonomy & Category Policy Engine (app/security/permissions.py)"]
    ORCH --> REG["Verified Tool Registry (app/tools/registry.py)"]

    REG --> PERC["Perception Engine (app/computer/perception.py)"]
    REG --> CTRL["Interaction Controllers (app/computer/controllers.py)"]
    REG --> FSIDX["Safe Filesystem Indexer (app/computer/fs_index.py)"]
    REG --> SYS["System & App Discovery (app/computer/system_info.py)"]

    PERC --> SWIFT["Native macOS Swift Helper (rivo-computer)"]
    CTRL --> SWIFT
    CTRL --> CDP["Isolated Browser Backend (Playwright / Chrome CDP)"]
    PERC --> VLM["Local Ollama Qwen 3.5 Vision (qwen3.5:4b)"]

    SWIFT --> AX["macOS AXUIElement & CGEvent"]
    SWIFT --> VIS["Apple Vision OCR"]
    SWIFT --> CGW["NSWorkspace & CGWindowList"]
```

---

## 2. Execution Loop (`OBSERVE -> ACT -> VERIFY -> RECOVER`)

Every computer-use turn executes through [orchestrator.py](file:///Users/khalid/khalid-ai/operator/app/agent/orchestrator.py) and [registry.py](file:///Users/khalid/khalid-ai/operator/app/tools/registry.py):

1. **OBSERVE:** Injects task-relevant long-term personal memory (`memory.format_context(query=goal)`) plus temporary live session state (`ComputerSessionState.format_prompt_context()`). The agent inspects active app/windows (`get_active_window`, `list_windows`), Accessibility tree (`inspect_accessibility_tree` / `find_ui_element`), browser DOM (`browser_read_page`), or screenshot + Apple Vision OCR (`capture_screen` / `browser_screenshot` + `ocr_screenshot`).
2. **PLAN:** Multi-step instructions invoke the structured `Planner` (`ExecutionPlan` Pydantic schema); short direct commands bypass the extra LLM call to keep local M5 latency low.
3. **SELECT TOOL & VALIDATE:** `ToolRegistry.execute()` validates arguments with Pydantic models and calls `PermissionChecker.check(tool_name, risk_level, args, category=spec.permission_category)` completely outside the LLM.
4. **EXECUTE:** Runs deterministic Python/Swift/CDP controllers using fixed argv arrays (zero arbitrary shell execution).
5. **OBSERVE AGAIN & VERIFY:** Tools with attached deterministic verifiers (`focus_window`, `capture_screen`, `browser_screenshot`, `copy_file`, `delete_file`) automatically verify post-action state and attach `"verified": bool` + `"verification": {"evidence": ...}` directly to the tool outcome. Visual changes are confirmed deterministically via SHA-256 diffing (`PerceptionEngine.compare_screenshots`).
6. **RECOVER OR REPORT:** Failures attach a structured `recovery_hint` instructing the agent to inspect the error, distinguish missing macOS permissions (`permission_required`) from stale UI elements (`stale_element`), re-observe before retrying, and never claim success without `"ok": true` + verification evidence. Duplicate failed calls are blocked by the orchestrator loop guard.

---

## 3. Core Subsystem Modules

| Module | File | Responsibility |
| --- | --- | --- |
| **Native Swift Bridge** | [rivo_computer.swift](file:///Users/khalid/khalid-ai/operator/app/computer/native/rivo_computer.swift), [native.py](file:///Users/khalid/khalid-ai/operator/app/computer/native.py) | Single-shot JSON CLI (`rivo-computer`) wrapping `ApplicationServices` (AX tree walk, semantic find, `AXPress`, `AXSetValue`, secure password field refusal), `CoreGraphics` (`CGEvent` click/type/key/scroll, `CGWindowList`), `AppKit` (`NSWorkspace`), and `Vision` (bilingual English/Arabic OCR). |
| **System & App Discovery** | [system_info.py](file:///Users/khalid/khalid-ai/operator/app/computer/system_info.py) | Passive hardware, macOS, CPU/RAM/disk, toolchain, Ollama model, browser, and categorized `.app` bundle discovery. |
| **Safe Filesystem Indexer** | [fs_index.py](file:///Users/khalid/khalid-ai/operator/app/computer/fs_index.py) | SQLite WAL metadata & preview index scoped to `authorized_roots` with strict sensitive path/extension/filename exclusions. |
| **Perception Engine** | [perception.py](file:///Users/khalid/khalid-ai/operator/app/computer/perception.py) | TCC permission probing, full/window/region `screencapture`, SHA-256 visual diffing, AX inspection, Apple Vision OCR, and Ollama Qwen 3.5 VLM screenshot analysis. |
| **Interaction Controllers** | [controllers.py](file:///Users/khalid/khalid-ai/operator/app/computer/controllers.py), [cdp.py](file:///Users/khalid/khalid-ai/operator/app/computer/cdp.py) | Semantic-first `DesktopController`, reusable `ApplicationController` (`open_and_verify`, `interact_with_element`), and dual-backend isolated `BrowserController` (Playwright if installed, zero-dependency local Chrome CDP fallback). |
| **Temporary Session State** | [session_state.py](file:///Users/khalid/khalid-ai/operator/app/computer/session_state.py) | Bounded in-memory working context (active app, last screenshot hash, active browser URL, opened apps, touched files, recent errors). Never permanently saves raw screenshots or AX trees to `PersonalMemoryStore`. |
| **Autonomy Policy Engine** | [permissions.py](file:///Users/khalid/khalid-ai/operator/app/security/permissions.py) | Configurable autonomy levels (`assisted`, `balanced`, `autonomous`), 11 permission categories, optional `data/autonomy_policy.json` overrides, hard security boundaries (`shell_execution`, `system_config`). |
| **Computer-Use Tool Registry** | [computer.py](file:///Users/khalid/khalid-ai/operator/app/tools/computer.py), [registry.py](file:///Users/khalid/khalid-ai/operator/app/tools/registry.py) | Registers 26 computer-use tools (51 total tools across Rivo) with Pydantic input schemas, permission categories, and deterministic verifier callbacks. |

---

## 4. Interaction Strategy Hierarchy (Reliability First)

1. **Deterministic APIs first:** Filesystem APIs (`fs_index`, `filesystem.py`), network diagnostics (`ping_host`, `scutil`), and system telemetry (`sysctl`, `Info.plist`) instead of asking a vision model to click through Finder or System Information.
2. **Browser DOM / CDP second:** Web workflows use isolated Chrome CDP / Playwright DOM selectors and `innerText` extraction rather than fragile pixel clicking.
3. **macOS Accessibility (`AXUIElement`) third:** Native desktop apps use semantic element resolution (`find_ui_element` → `click_element` via `AXPress`), automatically refusing `AXSecureTextField` password inputs.
4. **Vision OCR + VLM + Coordinates last:** Used only when semantic trees are absent (custom canvases, web canvas apps, or visual verification), grounding clicks via Retina-to-point coordinate conversion (`px / backingScaleFactor`).
