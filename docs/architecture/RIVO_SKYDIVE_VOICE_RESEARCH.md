# OpenAI Skydive Deep Research & Rivo Voice-Control Architecture Upgrade

> Evidence-based architectural study of OpenAI **Skydive** (ChatGPT desktop real-time voice-controlled computer-use agent), OpenAI **Realtime API** voice patterns, and local reference **Freefall**, translated into concrete local-first upgrades for Rivo on Apple Silicon (16 GB unified memory).

---

## 1. What OpenAI Skydive Actually Is

**Skydive** is OpenAI's real-time audio-visual macOS computer-use agent (originating from Software Applications Inc.'s **Sky** macOS assistant acquired by OpenAI and integrated into the ChatGPT desktop app). Unlike classical turn-based screenshot-and-wait computer-use agents, Skydive treats desktop control as a **continuous, interruptible, real-time voice-and-screen loop**.

### Core Skydive Technical Architecture
1. **Continuous Multimodal Transport:** Captures live macOS screen video via `ScreenCaptureKit` + hardware H.264 encoding (`VideoToolbox`) and microphone audio (PCM/Opus) over `LiveKitWebRTC.framework` directly into multimodal GPT-6 family models (e.g., GPT-6.1 Terra).
2. **Low-Latency Action DSL (`SkydiveEvents/1`):** Rather than waiting for verbose markdown replies, the model emits compact structured commands dispatched to a local helper (`SkydiveHelper.app`) using `CGEvent` / `IOHIDPostEvent` and the macOS Accessibility (`AXUIElement`) tree.
3. **Dual Operating Modes — Guide vs. Drive:**
   - **Guide Mode:** Draws visual highlights, circles, labels, and pointers on screen to coach the user without ever stealing the cursor or mutating the desktop.
   - **Drive Mode:** Operates the mouse, keyboard, and apps autonomously with immediate physical mouse takeover handoff.
4. **Speculative Execution & Pre-Completion Readiness:** Continuously tracks visual state and anticipates next actions while the user is still speaking or while prior steps settle, eliminating the multi-second dead time between speech endpoint and screen observation.
5. **Full-Duplex Barge-In & Live Mid-Action Steering:** Speaking while Skydive acts or talks immediately pivots or pauses execution without restarting from scratch, while OpenAI Realtime API's **`semantic_vad`** distinguishes unfinished pauses from complete commands and ignores casual backchannel fillers (`"yeah"`, `"uh-huh"`).
6. **Hardware Kill Switch & Safety Envelope:**
   - **Double-press `Esc` within 1.0 s** immediately halts execution and strips control.
   - Physical mouse movement hands cursor control straight back to the human.
   - Consequential external actions show explicit visual confirmation before executing.
   - Zero persistent storage of raw video or microphone audio.

---

## 2. Honest Comparison: Skydive (Cloud) vs. Freefall vs. Rivo

Rivo is **local-first on 16 GB Apple Silicon (Ollama + native Swift + Whisper/Apple Speech)**. We do **not** claim equivalence to OpenAI's cloud GPT-6 H.264 WebRTC streaming. Instead, Rivo implements every architectural principle that makes Skydive feel fast, steerable, and safe — while preserving 100% local privacy, deterministic policy enforcement, and bilingual English + Egyptian Arabic voice control.

| Capability | OpenAI Skydive (Cloud) | Freefall Reference | Rivo (Before) | Rivo (After This Upgrade) |
| :--- | :--- | :--- | :--- | :--- |
| **Media & Inference** | Cloud GPT-6 WebRTC (H.264 + Opus) | Cloud Live API + local AX | Local Ollama + Apple/Whisper ASR | Local Ollama MLX (`2b`/`4b`/`9b` + `rivo-personal`) + speculative pre-observation |
| **Zero-LLM Reflexes** | Fast DSL (~100–300 ms) | `instant.py` (~10 ms) | Partial (`Cmd+Tab` bug on tab switch!) | Full bilingual EN+AR reflex grammar (`~10 ms`, `0` tokens, fixed `Ctrl+Tab`, browser-scoped `back`/`forward`/`reload`/`new tab`/`find`, 15s scroll momentum, instant mode switch) |
| **Mid-Action Voice Steering** | Live barge-in & pivot | Live steering | **Blocked** (`_worker.isRunning()` blocked Talk, barge-in & voice approval!) | **Live** Push-to-Talk Steer (`Ctrl+Space`/HUD), explicit barge-in during TTS/execution, live `[LIVE VOICE REDIRECT]` injection |
| **Voice Approval & Revision** | Interactive confirm | Gate confirmation | UI spoke prompt, but mic was blocked! | Live voice approve, deny, AND draft revision (`"make it shorter"`, `"خليه اقصر"`) via wired `VoiceSessionCoordinator` |
| **Guide vs. Drive Modes** | Guide overlay + Drive | 4 modes (`dry-run`/`background`/`drive`/`guide`) | UI menu toggle only; LLM prompt unaware | Voice-switchable (`"guide mode"`, `"drive mode"`, `"وضع الارشاد"`), auto Guide-intent detection (`"where is..."`), dedicated `"guide"` inference profile + prompt rules |
| **End-of-Turn & Backchannel** | Realtime `semantic_vad` | Partial intent + stop check | Fixed silence timer only | Local ~0.05 ms `semantic_vad.py` (`complete_fast` 0.55s, `incomplete` 2.8s, `backchannel` filler filter in EN + AR) |
| **Speculative Screen Context** | Always-on video stream | Live 1 FPS diff crops | Synchronous `frontmost` AFTER speech ends (~150–400 ms stall) | `ScreenContextPrefetcher` warms active app + shallow AX summary in background on speech onset (~0.01 ms hit on run) |
| **Hardware Kill Switch** | Double-`Esc` (<1s) + mouse takeover | `Esc` + cursor watch | Single-`Esc` pause only | Timed **double-`Esc` (≤1.0 s)** hard emergency stop + single-`Esc` pause + physical mouse takeover |
| **Privacy** | Cloud streaming | Cloud Live API | 100% local, zero saved audio | 100% local, zero saved audio/video, owner-only vault |

---

## 3. Empirical Local Model Benchmark (Apple Silicon M5, 16 GB RAM, Ollama MLX)

Every installed local model was benchmarked live on this machine across three Skydive voice-control tasks (`voice_click`, `guide_annotate`, `voice_redirect`) with `think=False`, `repeat_penalty=1.0`, `temperature=0.08`, `num_predict=256`:

| Model | Size / Runner | `voice_click` | `guide_annotate` | `voice_redirect` | Accuracy | Warm Throughput |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `qwen3.5:2b` | 3.11 GB (MLX mxfp8) | 2101 ms (cold) / OK | **1059 ms** / OK | **757 ms** / OK | **3/3 (100%)** | **43.2–44.7 tok/s** |
| `qwen3.5:4b` | 3.97 GB (MLX nvfp4) | **1582 ms** / OK | 1754 ms / OK | 1108 ms / OK | **3/3 (100%)** | **32.2–33.3 tok/s** |
| `rivo-personal:latest` | 3.97 GB (MLX nvfp4) | 1632 ms / OK | 1844 ms / OK | **965 ms** / OK | **3/3 (100%)** | **31.1–32.1 tok/s** |
| `qwen3.5:9b` | 7.64 GB (MLX) | 3355 ms / OK | 2581 ms / OK | 940 ms / OK | **3/3 (100%)** | 21.3–36.6 tok/s |
| `deepseek-coder-v2:latest` | 8.91 GB (GGUF Q4_0) | Excluded (no native tool calling) | — | — | N/A | Excluded |

### Evidence-Backed Routing Strategy (`app/llm/router.py` & `app/llm/profiles.py`)
- **Zero-LLM Reflex Layer (`app/voice/fast_path.py`):** Handles scroll, scroll repeat momentum, tab switching (`Ctrl+Tab`), browser navigation (`back`, `forward`, `reload`, `new tab`, `find`), zoom, global `undo`, single-app focus, typing, and Guide/Drive mode switching in **~10–50 ms** with **0 model tokens**.
- **Resident 4B Sweet Spot (`qwen3.5:4b` / `rivo-personal:latest`):** Keeps one ~4.0 GB MLX model warm in unified memory for `voice_control` (`temperature=0.08`, `num_predict=512`, `num_ctx=12288`) and `guide` (`temperature=0.15`, `num_predict=384`) turns — avoiding 5–15 s RAM swap stalls on 16 GB unified memory.
- **Heavy-Primary Guard in `auto` mode:** If the user selects `qwen3.5:9b` as primary while `auto` routing is on, short single-step `voice_control` and `guide` turns automatically route to resident `rivo-personal:latest` / `qwen3.5:4b` / `qwen3.5:2b` to cut latency in half (from ~3.3 s down to ~1.0–1.6 s), reserving `qwen3.5:9b` for long multi-step planning, coding, and error recovery.

---

## 4. Key Modules Upgraded

- [`app/voice/semantic_vad.py`](../../app/voice/semantic_vad.py): Local deterministic `semantic_vad` (`complete_fast` / `complete` / `incomplete` / `backchannel`), Guide-intent detection, and bilingual voice navigation-mode parser.
- [`app/voice/fast_path.py`](../../app/voice/fast_path.py): Fixed macOS `Ctrl+Tab` / `Ctrl+Shift+Tab`, added browser-scoped `back`/`forward`/`reload`/`new tab`/`find`, global `undo`, 15-second `ScrollMomentumState`, Arabic scroll/tab/mode grammar, unquoted `type`, and strict Guide/Dry-run mutation blocking.
- [`app/computer/prefetch.py`](../../app/computer/prefetch.py): Single-flight `ScreenContextPrefetcher` warming active app + shallow AX summary on speech onset (~0.01 ms cache hit inside `Orchestrator`).
- [`app/llm/profiles.py`](../../app/llm/profiles.py), [`app/llm/router.py`](../../app/llm/router.py), [`app/llm/prompts.py`](../../app/llm/prompts.py), [`app/agent/orchestrator.py`](../../app/agent/orchestrator.py): Dedicated `voice_control` and `guide` profiles/roles, Guide-mode prompt enforcement, `[VOICE INTERACTION]` conciseness, and prefetcher integration.
- [`app/voice/coordinator.py`](../../app/voice/coordinator.py), [`app/voice/wake.py`](../../app/voice/wake.py), [`app/ui/window.py`](../../app/ui/window.py), [`app/ui/workers.py`](../../app/ui/workers.py): Unblocked live mid-action Push-to-Talk steering, explicit barge-in, hands-free voice approval & draft revision, milestone-only narration, backchannel filler suppression, and double-`Esc` hardware kill switch.

---

## 5. Honest Remaining Limitations (Local vs. Cloud)

1. **No continuous 1–30 FPS local VLM video stream:** Running a local vision model every second on 16 GB unified memory would saturate GPU/RAM and hurt battery. Rivo instead combines ~0 ms speculative AX pre-observation with on-demand screenshots + Vision OCR/VLM grounding only when AX elements are unavailable.
2. **True full-duplex simultaneous speaking+hearing without hardware AEC:** macOS `say` TTS over laptop speakers can bleed into the mic; Rivo mitigates this via echo text matching (`is_own_echo`) + lightweight `barge_in` wake mode, and headphones remain ideal for zero-false-trigger barge-in.
3. **Sub-second multi-step reasoning:** While instant reflexes run in ~10 ms and warm `qwen3.5:2b`/`4b` tool turns run in ~0.76–1.6 s, multi-step plans still take several seconds locally compared to datacenter H100/B200 inference.
