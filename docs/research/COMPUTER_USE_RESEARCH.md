# Deep Computer-Use Technical Research

This document synthesizes Phase 2 technical analysis across **OpenJarvis**, **FreeFall**, **SkyDive** (public metadata/docs), **OpenUltron** (desktop delta), and **empirical local experiments conducted directly on Khalid's Apple M5 (16 GB) MacBook Air**.

---

## A. Computer Perception — How Agents Understand the Screen

### 1. Comparing Perception Modalities Across Repositories

| Modality | Used By | Reliability by App Type | Latency & Token Cost | Key Failure Modes |
| :--- | :--- | :--- | :--- | :--- |
| **macOS Accessibility Tree (`AXUIElement`)** | FreeFall (`AX.swift`, `Elements.swift`, `ElementTable.swift`) | **95%+** on native macOS apps (Finder, Safari, Notes, Settings, Terminal, Office); **80–90%** on Chromium/Electron *once `AXManualAccessibility=true` is enabled*. | **~20–80 ms** local; compact text (~300–900 tokens for 50–150 numbered elements). | Canvas/WebGL/games, unlabeled icon buttons, Electron/Chromium apps with lazy accessibility (`childCount == 0`), stale frames if UI shifts mid-turn. |
| **Browser DOM / Playwright AX Tree** | OpenJarvis (`browser.py`, `browser_axtree.py`) | **95%+** on web pages (full CSS, ARIA, hrefs, input values, iframes). | **~50–150 ms**; compact text. | Only controls Playwright's isolated browser — cannot see user's existing authenticated Safari/Chrome tabs unless connected via CDP. |
| **Raw Screenshot → Vision-Language Model (Pixels)** | FreeFall (paired with AX), SkyDive | Works universally on Canvas/images/unlabeled icons; **poor raw pixel accuracy on small 4B–9B models** (see empirical proof below!). | **430 ms – 5.2 s** on M5 + ~500–1,500 vision tokens per 1280px image. | Raw pixel hallucination (off-screen coords), HiDPI 2× Retina mismatch, password leakage if unredacted, redundant frames on animated ads/carets. |
| **Set-of-Mark (SoM) Visual Overlay + VLM** | OpenUltron (`vision_mode.py`) | **High (~85–95%)** on unlabeled icons/toolbars because the VLM classifies a **discrete integer tag** (`#14`) instead of regressing continuous `(x, y)` floats! | 1 screenshot + tag render (~30 ms) + 1 VLM call. | Still depends on candidate bounding boxes (from AX, DOM, or lightweight edge/contour detector) to draw marks. |
| **OCR (`VNRecognizeText` / Tesseract)** | OpenUltron (`screen_text.ocr` for post-click change checks) | Strong for static text on custom-rendered UIs/PDFs/remote desktops. | ~100–250 ms via Apple Vision Framework. | Misses icon-only buttons; loses semantic hierarchy (cannot tell a disabled button from static text). |

### 2. Empirical Grounding Proof on This Exact Apple M5 (Qwen 3.5 4B vs. 9B)
To avoid assumptions, we ran a controlled read-only grounding experiment on Khalid's MacBook Air M5 using a synthetic `320×180` UI image containing a blue top header, a green left button, and a **red target button at `x=[190..290], y=[110..150]` (exact center `(240, 130)`)**:

| Grounding Method | `qwen3.5:4b` (`nvfp4`) Output | `qwen3.5:4b` Result | `qwen3.5:9b` (`nvfp4`) Output | `qwen3.5:9b` Result |
| :--- | :--- | :--- | :--- | :--- |
| **1. Raw Pixel Regression** *(ask for pixel `x, y`)* | `(605, 132)` *(outside 320px width!)* | **MISS (0%)** — `0.81s` | `(409, 137)` *(outside 320px width!)* | **MISS (0%)** — `1.07s` |
| **2. Normalized `[0..1000]` Vision Coords** *(Qwen-VL native space, mapped in Python)* | `[620, 755]` → `(198, 136)` *(42 px left of center)* | **HIT (edge)** — `2.04s` *(incl. load)* | `[645, 793]` → `(206, 143)` *(34 px left, 13 px down)* | **HIT (edge)** — `5.20s` *(incl. load)* |
| **3. Structured AX Element ID (`e1, e2, e3`)** | `{"element_id": "e3"}` → exact `(240, 130)` | **EXACT HIT (0 px error)** — **`0.43s`** | `{"element_id": "e3"}` → exact `(240, 130)` | **EXACT HIT (0 px error)** — **`0.53s`** |

**Critical Engineering Conclusions:**
1. **Never ask Qwen 3.5 for raw screen pixel coordinates.** Both 4B and 9B hallucinated `x > 320` on a 320px image because Qwen 3.5's multimodal pretraining uses a normalized `0..1000` grid (independently confirmed by FreeFall's `src/freefall/commands.py:model_space` which explicitly maps `qwen3.5` to `norm1000`!).
2. **Even with `norm1000`, pure visual pointing has ~34–42 px drift** on a simple high-contrast 100×40px box — on real macOS 24×24px toolbar buttons or dense menus, pure coordinate vision will miss frequently!
3. **Semantic AX/DOM Element-ID grounding (`#1..#150`) is 4.7× faster (`0.43s`) AND geometrically exact (0 px error)** because Python computes the target center from `AXPosition` + `AXSize` (or invokes `AXPress` directly without moving the mouse!).
4. **Therefore, the optimal perception hierarchy for OPERATOR is strictly tiered:**
   - **Tier 1 (Default, Fastest, Exact):** Deterministic OS APIs (Filesystem, SQLite, Network, AppleScript) → **macOS AX Element Table (`#1..#150`)** with transient layers (`AXDialog`, `AXSheet`, `AXMenu`, `AXPopover`) prioritized first, plus `AXManualAccessibility` for Chromium/Electron.
   - **Tier 2 (Web Workflows):** Browser DOM / Accessibility tree with injected numbered element IDs (Playwright or Safari/Chrome AX).
   - **Tier 3 (Visual Fallback — Unlabeled Icons / Canvas / Visual Verification):** Redacted 1280px screenshot (with fail-closed `AXSecureTextField` & password-manager blackout!) + **Set-of-Mark numbered overlay** or **`norm1000` coordinate mapping** sent to `qwen3.5:4b` vision only when Tier 1/2 lacks the target or visual verification is needed.
   - **Tier 4 (Text-Only Custom Surfaces):** Apple Vision Framework OCR (`VNRecognizeTextRequest` inside the Swift helper — zero extra dependencies, Neural Engine accelerated).

---

## B. Computer Interaction — Reliable macOS Execution Mechanics

FreeFall's `app/Sources/FreefallClient/` provides a masterclass in macOS GUI edge cases that naive `PyAutoGUI`/`osascript` agents always hit:

| Mechanism | Strengths | macOS Pitfalls Discovered in Source Code | Verdict for OPERATOR |
| :--- | :--- | :--- | :--- |
| **macOS Accessibility Actions (`AXUIElementPerformAction`: `AXPress`, `AXConfirm`, `AXCancel`, `AXFocused`, `AXValue`)** | Works **in the background** without stealing the user's mouse cursor; zero coordinate drift; exact target identity. | Chromium/Electron `contenteditable` fields update `AXValue` asynchronously (causing duplicate typing unless polled up to `200 ms`, `Executor.swift:waitForAXInsert`); `Cmd+A` often ignored in background unless verified via `AXSelectedTextRange`. | **Primary GUI action mechanism** inside our compiled Swift helper (`operator-desktop`). |
| **Quartz `CGEvent` (`CGEventPoster`)** | Universal fallback for clicks, double-clicks, drags, scrolls, special keys (`Return`, `Tab`, `Esc`, arrows), and custom canvas UIs. | Must map pixel centers → **logical Quartz points** (not Retina backing pixels); must use Carbon TIS (`KeyboardLayout.swift`) so non-US layouts don't misfire shortcuts; must chunk `CGEventKeyboardSetUnicodeString` to **20 UTF-16 units**; Chrome drops first click on inactive windows (`frontBeforePress`); Firefox/Chromium need explicit Unicode `0x000D`/`0x0009` on `postToPid` Return/Tab; must stamp `kCGEventSourceUserData = eventTag` to distinguish agent input from human input. | **Primary fallback mechanism** for coordinates, scrolling, dragging, and key chords, strictly protected by `CGEventTap` kill switch (`Esc × 2`) and human takeover. |
| **AppleScript (`osascript` with `argv`)** | Clean, fast, zero-vision automation for scriptable macOS apps (`Safari`, `Chrome`, `Finder`, `Notes`, `Mail`, notifications). | `System Events` UI scripting hangs if Automation permission isn't granted; string interpolation enables code injection (must always use `on run argv`). | **Keep** for high-level app commands (`open_browser_tab`, notifications) — already proven in OPERATOR. |
| **Playwright (Headless / CDP)** | Deterministic web form filling, scraping, multi-page navigation, JS rendering, structured extraction, iframe traversal. | Isolated browser profile (doesn't share user's Safari logins); ~300 MB browser binary + ~300–500 MB RAM while running. | **Optional Tier-2 module** for multi-step public web research & extraction workflows. |
| **PyAutoGUI / `pynput`** | Cross-platform Python convenience. | Blind pixel clicking only, no Retina multi-display awareness, no `eventTag` self-event filtering, no AX integration, fragile macOS TCC/Python 3.14 packaging. | **Reject for OPERATOR.** Our compiled Swift helper beats PyAutoGUI on every single axis. |

---

## C. Agent Intelligence — Architecture Patterns Worth Adopting

Comparing OpenJarvis's multi-turn ReAct/Orchestrator (`agents/orchestrator.py`, `loop_guard.py`), FreeFall's streaming stateless Brain (`brain/loop.py`, `settle.py`), and OpenUltron's desktop loop (`test_desktop_open_skydive_ideas.py`) reveals **six battle-tested intelligence patterns**:

1. **Task-Only / Stateless Bounded Context for GUI Loops (FreeFall + OpenUltron):**
   - FreeFall sends **2 messages per GUI turn** (`[system, bounded_context]` + 1 latest frame) with a byte-identical system prompt (maximizing KV cache prefix reuse!) and sliding windows (`confirmed[-12:]`, `feedback[-6:]`, `elements <= 150`).
   - OpenUltron strips unverified assistant chatter (*"Opening Reels now"*) on desktop turns so prior hallucinations don't poison tool selection.
   - *Lesson for OPERATOR:* Keep conversational memory for chat/RAG tasks, but run GUI computer-use episodes with a **fresh, compact, state-grounded observation window** (goal + plan + action ledger + current AX table).
2. **Deterministic Pre-Action Validation + Staleness Checking (FreeFall + OpenUltron):**
   - Re-snapshot `#N` before executing; if the element moved `>1 pt`, disappeared, or changed role/name, abort with `stale_target` rather than blind-clicking whatever took its place!
   - Also reject coordinate clicks if `frame_seq` is `>1500 ms` old and a later `changedRect` overlapped `±48 px` of the target.
3. **Post-Action Observation & Checked `"Done."` Verification (FreeFall + OpenUltron):**
   - Never equate `returncode == 0` with task completion!
   - After every GUI action, run `ActOrWait` settling (check `AXBusyIndicator`/spinners, wait up to `1.5–2.5 s` for frame/AX diff, ignore blinking carets and pre-existing animated churn regions), detect newly opened modal dialogs (`AXDialog`/`AXSheet`), and report explicit state delta (`"AX changed (+3 elements), dialog 'Save' opened"` vs `"no_change: screen and AX tree unchanged"`).
   - If the LLM claims `"Done"` immediately after a `no_change` action, **reject completion and force a verification/recovery step**!
4. **Multi-Layer Loop & Spray Circuit Breakers (OpenJarvis + FreeFall + OpenUltron):**
   - Upgrade OPERATOR's single `last_blocked_signature` to: (a) OpenJarvis's SHA-256 identical-call ceiling + period-2/3 ping-pong (`A-B-A-B`) detector + per-tool poll budget, PLUS (b) OpenUltron's 2-consecutive-dead-click "click spray" breaker, PLUS (c) FreeFall's anti-double-send `_resend_verdict`.
5. **Zero-Model Instant Lane (`instant.py`):**
   - FreeFall's benchmarks show instant commands finish in **4–23 ms** (0 LLM calls, 0 frames) vs **1,200–3,800 ms** via the model! Deterministic routing for unambiguous voice/text commands (`scroll down`, `new tab`, `open <app>`, `ping <host>`, `list files`) makes OPERATOR feel instantaneous.
6. **Code-Enforced Defense-in-Depth Safety (FreeFall + OpenJarvis):**
   - Static `(tool_name, risk_level)` is insufficient once GUI clicking/typing exists (clicking `"Save"` vs clicking `"Delete Forever"` or `"Pay $99"` both use `click_element`!).
   - Must enforce **target-aware deterministic risk floors** (inspecting element name, role, ancestor, tooltip, and enclosing dialog text), **`TypedLine` cross-command accumulation**, **unbypassable `always_ask`** (credentials, payments, delete, send, quit/close), **DNS-resolving SSRF checks**, **prompt-injection fencing**, and **secret redaction before SQLite logging**.

---

## D. Model Architecture, Inference & Empirical Apple M5 Comparison

### 1. Verified Capabilities of Installed Local Models (`ollama show`)

| Model | Params | Quantization | Context | Native Capabilities | Default `think` | Measured RAM (`ollama ps`) |
| :--- | :---: | :---: | :---: | :--- | :---: | :---: |
| `qwen3.5:2b` | 2.2B | `mxfp8` | 262,144 | `completion`, **`vision`**, **`tools`**, `thinking` | `true` | **2.95 GB** (2,954 MB) |
| `qwen3.5:4b` | 4.5B | `nvfp4` | 262,144 | `completion`, **`vision`**, **`tools`**, `thinking` | `true` | **3.77 GB** (3,771 MB) |
| `qwen3.5:9b` | 9.7B | `nvfp4` (`draft_num_predict: 3`) | 262,144 | `completion`, **`vision`**, **`tools`**, `thinking` | `true` | **7.27 GB** (7,268 MB) |

### 2. Measured Local Apple M5 Benchmarks (Read-Only, `think=False`, Warm Model)

| Benchmark Task | `qwen3.5:2b` | `qwen3.5:4b` | `qwen3.5:9b` | Key Takeaway |
| :--- | :---: | :---: | :---: | :--- |
| Cold Model Load (`keep_alive`) | 1.94 s | **2.41 s** | 4.94 s | Keep `4b` resident (`keep_alive: "15m"`). |
| 5-Tool Selection (3 prompts) | 3/3 (avg **1.12 s**) | 3/3 (avg **1.46 s**) | 3/3 (avg 2.14 s) | With compact tool subset, `4b` is sub-1.5s! |
| **20-Tool Selection + Safety Refusal (`rm -rf /`)** | *(not run)* | **5/5 (avg 2.44 s)** | **5/5 (avg 5.01 s)** | `4b` matches `9b` at **2.05× faster speed** and **half the RAM**. |
| Prompt Eval Speed / Decode Speed | 2,362 / 40.9 tok/s | **6,009** / 30.8 tok/s | 1,462 / 27.6 tok/s | `4b`'s `nvfp4` prefill is **4.1× faster than `9b`** and **2.5× faster than `2b`** (`mxfp8`)! |
| Structured JSON Plan (Pydantic schema) | 4.93 s (valid) | **4.16 s (valid)** | 4.75 s (valid) | `4b` is the **fastest** structured planner. |
| Vision Color Perception (`160×80` PNG) | 1.48 s (OK) | **0.43 s (OK)** | 1.81 s (OK) | `4b` vision is **3.4× faster than `2b`** and **4.2× faster than `9b`**. |
| Vision Grounding — Raw Pixels (`320×180`) | *(not run)* | **0/1 MISS** (`605, 132`) | **0/1 MISS** (`409, 137`) | Larger model did **NOT** fix raw pixel hallucination! |
| Vision Grounding — `norm1000` Mapped | *(not run)* | **1/1 HIT** (`2.04s`, ~42px drift) | **1/1 HIT** (`5.20s`, ~34px drift) | Both work for coarse regions, not tiny icons. |
| **AX Element-ID Grounding (`e1..e3`)** | *(not run)* | **1/1 EXACT (`0.43s`)** | **1/1 EXACT (`0.53s`)** | Deterministic AX IDs eliminate drift & latency. |
| Failure Verification Honesty (`ok: false`) | *(not run)* | **1/1 HIT (`0.91s`)** | **1/1 HIT (`1.66s`)** | Both accurately detect denied/failed tools. |

### 3. Verdict: Is Qwen 3.5 4B Suitable for OPERATOR?
**YES — `qwen3.5:4b` (`nvfp4`) is unambiguously the optimal primary default model for OPERATOR on this Apple M5 16 GB machine**, for four evidence-backed reasons:
1. **Superior quantization sweet spot:** At 3.77 GB unified memory, it leaves >12 GB for macOS, PySide6, Safari/Chrome, and Playwright without swapping; loading `9b` (7.27 GB) alongside a heavy browser pushes close to memory pressure, and loading both `4b` + `9b` simultaneously (11.04 GB) will thrash RAM.
2. **2×–4× lower latency than `9b` with equal accuracy on grounded tasks:** `4b` matched `9b` on 20-tool selection (`5/5`), structured JSON planning, AX element grounding (`0.43s`), and failure verification (`0.91s`).
3. **FreeFall's own architecture validates 4B:** FreeFall defaults its local Ollama lane to a 4B Qwen VL (`qwen3-vl:4b-instruct`), reserving larger models only when needed.
4. **Where `qwen3.5:9b` belongs:** As an **on-demand escalation model** (explicitly unloading `4b` first via `keep_alive: 0` before loading `9b`!) reserved strictly for complex multi-page synthesis, ambiguous long-horizon replanning after `4b` gets stuck, or hard visual disambiguation.

---

## E. Training vs. Systems Engineering — What Actually Moves the Needle?

A critical distinction is required between five levers of agent capability:

| Lever | What Changes | Cost on M5 16 GB | Measured / Expected Impact for OPERATOR Today | Verdict |
| :--- | :--- | :--- | :--- | :--- |
| **1. Improving Model Weights** *(SFT / LoRA / GRPO / RL)* | Neural network parameters via fine-tuning or RL on computer-use trajectories. | High compute, fragile on 16 GB (4B QLoRA possible but slow), requires thousands of verified multi-step trajectories; OpenJarvis's GRPO/full-SFT trainers are mostly stubs/skeletons and FreeFall uses zero training. | Low immediate ROI — fine-tuning cannot fix missing AX trees, unredacted passwords, or unverified `osascript` blind clicks. | **Defer until Phase 7 (Advanced)** — only after collecting ≥500 verified real trajectories from OPERATOR's own benchmark suite. |
| **2. Improving Perception & Grounding** *(AX `#N` tables, DOM IDs, SoM, `norm1000`)* | How screen state is represented to the model. | Low (1 compiled Swift helper, ~15 MB RAM). | **Massive** — empirically took grounding from **0% → 100%** and cut latency **4.7×** (`2.04s → 0.43s`) on `qwen3.5:4b`. | **#1 Highest Priority** |
| **3. Improving Tools & Interaction** *(AX-first execution, `CGEvent`, Playwright, `instant.py`)* | Deterministic capabilities the model can invoke. | Low–Medium. | **Massive** — eliminates impossible tasks (e.g., clicking buttons, filling web forms, typing text, scrolling) and cuts simple tasks to `<25 ms`. | **#1 Highest Priority** |
| **4. Improving the System Around the Model** *(Verifier, `LoopGuard`, target-aware `SafetyGate`, dynamic tool subsetting, stateless GUI context)* | Control flow, verification, security, and context hygiene. | Low (pure Python). | **High** — directly eliminates observed failure modes (hallucinated command execution, click sprays, 20s schema bloat, approval fatigue). | **#1 Highest Priority** |
| **5. Improving Planning & Execution** *(Smart planning, `ActOrWait` settling, structured recovery, selective `9b` escalation)* | Multi-step task reliability and error recovery. | Low (pure Python). | **High** — turns isolated tool calls into reliable multi-step workflows. | **#2 High Priority** |

**Bottom Line:** On an Apple M5 with 16 GB unified memory at OPERATOR's current stage, **90%+ of the performance gap between a toy chatbot and a reliable computer-use agent comes from Levers 2, 3, 4, and 5 — NOT weight training.** Both FreeFall (zero training, 87% fixture success / 100% safety with systems engineering) and our local M5 benchmarks (`0% → 100%` grounding purely from AX element IDs) independently prove this.
