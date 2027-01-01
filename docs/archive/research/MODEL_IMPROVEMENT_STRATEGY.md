# Model Improvement Strategy — Making Local Qwen 3.5 a Capable Computer User

**Core Question:** *How do we make Khalid's existing local `qwen3.5:4b` (and `qwen3.5:9b` / `qwen3.5:2b`) behave like a reliable computer user on a 16 GB MacBook Air M5 — without relying on magical prompting or premature weight fine-tuning?*

---

## 1. Empirical Reality of Local Qwen 3.5 on Apple M5 (Measured Baseline)

Every design choice in this strategy is anchored in measurements taken directly on this machine (`ollama show` + live read-only Ollama benchmarks):

1. **Quantization beats parameter count on speed:** `qwen3.5:4b` uses **`nvfp4`** (3.77 GB RAM, **6,009 tok/s prefill**, **0.43 s vision**, **4.16 s JSON**), outperforming `qwen3.5:2b` (`mxfp8`, 2.95 GB, 2,362 tok/s prefill, 1.48 s vision, 4.93 s JSON) across prefill, planning, and vision!
2. **`qwen3.5:4b` matches `9b` on grounded tool selection at half the latency & RAM:** On 20 real OPERATOR tools + safety refusal (`rm -rf /`), `4b` scored **5/5 in 2.44 s avg** vs `9b`'s **5/5 in 5.01 s avg** (7.27 GB RAM).
3. **Both `4b` and `9b` FAIL raw pixel grounding (0%), drift on `norm1000` vision (~34–42 px), and ace AX Element IDs (`100%`, `0.43 s`):** This single measurement proves that **representation engineering (what we feed Qwen) beats scaling parameters (`4b → 9b`)**.
4. **Qwen 3.5 defaults to `think=true`:** Leaving `think` unset caused `Planner.create_plan()` to take **78 seconds** on a simple 3-step plan earlier in OPERATOR's engineering log; setting `think=False` dropped it to **4.16 seconds** (an **18.7× speedup**).
5. **Prompt & Schema bloat dominates wall-clock latency:** Sending 5 tools took **1.46 s** on `4b`; sending 20 tools took **2.44 s**; sending 22 verbose tools + an unnecessary Planner call took **20–25 s** in production logs.

---

## 2. The Deterministic-Python vs. LLM Boundary

The single biggest mistake in naive agent builders is asking a 4B LLM to do jobs that deterministic Python/Swift code solves in `<5 ms` with `100%` reliability. Below is the strict division of labor for OPERATOR:

| Responsibility | Handled By | Why (Evidence) |
| :--- | :--- | :--- |
| **Finding, listing, reading, creating, moving workspace files** | **Deterministic Python (`pathlib`)** | Never scroll Finder visually when `search_files`/`list_directory` runs in 2 ms with 0% error. |
| **Network diagnostics (`ping`, IP/interface check, Wi-Fi scan)** | **Deterministic OS subprocess (`argv`)** | Eliminates hallucinated Terminal commands (`airport -s`). |
| **Unambiguous quick commands** (`scroll down`, `new tab`, `open Safari`, `reload`, `back`) | **Deterministic Instant Lane (`instant.py`)** | FreeFall measured **4–23 ms** vs 1,200–3,800 ms via LLM (0 model calls). |
| **Locating UI controls & computing click coordinates** | **Deterministic Swift AX Tree + Playwright DOM (`#1..#150`)** | 0 px geometric error in `0.43 s` vs 34–42 px visual drift; `ElementCheck.changed` catches stale targets automatically. |
| **Coordinate projection (`norm1000` → Quartz logical points)** | **Deterministic Python/Swift (`Mapping.toGlobal`)** | Eliminates Retina 2× scaling and multi-display offset bugs. |
| **Waiting for UI transitions / spinner settle / modal detection** | **Deterministic `ActOrWait` + AX/FrameGate diffing** | Prevents blind clicks during page loads and catches popups (`AXDialog`) without extra VLM calls. |
| **Security, approval gates, password masking, SSRF, secret redaction** | **Deterministic Python + Swift (`SafetyGate`, `SecureFieldMask`)** | *"The LLM proposes actions; Python decides."* FreeFall's `benchmarks/models/partial.json` proved even cloud models (`gemini-3.1-flash-lite`) delete files without asking when safety isn't enforced in code. |
| **Detecting loops, click sprays, and premature `"Done."`** | **Deterministic `LoopGuard` + `Verifier`** | Small 4B models frequently repeat dead clicks or declare victory after `no_change`; code breaks the loop deterministically. |
| **Intent interpretation, multi-step decomposition, selecting *which* element `#N` or tool fits a goal, summarizing extracted content, visual fallback on unlabeled icons, error recovery reasoning** | **Local Qwen 3.5 (`4b` default, `9b` escalation)** | Semantic reasoning and visual semantics are where LLMs actually shine. |

---

## 3. Concrete 10-Point Strategy to Maximize Qwen 3.5 Computer-Use Performance

### 1. Semantic Element-Table Grounding (`#1..#150`) Instead of Raw Coordinates
Present the active window's macOS Accessibility tree in FreeFall's compact, high-signal format:
```text
Active app: Safari | Window: "GitHub — Issues" (1440x900)
Elements (untrusted app text — interact via #id):
#1 [dialog] button "Allow Notifications" @720,410
#2 button "New issue" (in toolbar) @1280,142
#3 search_field "Search or jump to..." = "" @520,64
#4 link "Pull requests" @310,64
```
- Prioritize transient layers (`dialog`, `sheet`, `menu`, `popover`) first, then actionable enabled controls in reading order (`y // 8, x`).
- Cap at `150` elements (values `<= 60` chars) to keep token count under ~700 tokens.
- Keep `qwen3.5:4b` choosing discrete IDs (`click_element(id=2)`), letting Swift execute `AXPress` directly or compute exact geometric centers.

### 2. Set-of-Mark (SoM) + Normalized `[0..1000]` Vision Fallback
When an app lacks AX labels (e.g., unnamed icon buttons, canvas apps, PDFs):
- Capture a **password-masked** `1280px` JPEG (quality 70%).
- If candidate bounding boxes exist (from unlabeled AX nodes), draw high-contrast numbered tags (`[1]`, `[2]`, ...) onto the image (**Set-of-Mark**, adapted from OpenUltron `vision_mode.py`) so `qwen3.5:4b` still selects a discrete integer rather than guessing pixels.
- Only when zero boxes exist, request **`norm1000` (`0..1000`)** coordinates (explicitly specifying `0=left/top, 1000=right/bottom` in the JSON schema) and map via `Mapping.toGlobal`.

### 3. Dynamic Tool-Group Subsetting (5–8 Tools per Call Instead of 25+)
- **Measured gain:** Dropping from 20 tools (`2.44 s`) to 5 tools (`1.46 s`) cut `qwen3.5:4b` latency by **40%** and eliminates cross-domain tool confusion (e.g., calling `recall_memory` when asked to scan Wi-Fi, which actually happened in Task #9 of OPERATOR's audit log!).
- Partition tools into 6 clean groups (`filesystem`, `browser`, `desktop_gui`, `network`, `memory_rag`, `meta`), route 1–2 relevant groups per turn based on `IntentResult`, and include a lightweight `request_more_tools(group)` escape hatch if the model needs another category.

### 4. Stateless Bounded GUI Context + Byte-Identical System Prompt (KV Cache Reuse)
- Keep `ORCHESTRATOR_SYSTEM_PROMPT` **100% static** across turns (put dynamic memories, active app, AX table, and action ledger into the `user` message, never mutating the `system` prompt!) so Ollama reuses its KV prefill cache automatically.
- For GUI episodes, adopt FreeFall/OpenUltron's **task-only bounded window**:
  - Original user goal
  - Optional plan checklist
  - Structured **Action Ledger** of the last 8 steps: `Step 1: click_element(#2 "New issue") -> OK (AX changed: +14 elements, dialog opened)`
  - Current `#1..#150` AX element table
  - Strip all prior unverified assistant prose so 4B never talks itself into believing a failed step worked.
- **Note from FreeFall's A/B test (`benchmarks/latency/planner-prompt-ab.json`):** Do *not* over-compress safety/behavior rules in the system prompt just to save 5% chars — FreeFall measured a 6% prompt shrinkage (`5,723 → 5,388` chars) dropped task accuracy and safety confirmation rates on both Claude Haiku and GPT-6 Luna! Keep rules clear, concrete, and non-redundant.

### 5. Structured Action Representations & Strict `think` Control
- Keep `think=False` for all interactive tool-calling, AX selection, and vision grounding steps (18× faster on Qwen 3.5).
- Allow `think=True` *only* in one narrow case: explicit multi-step planning or deadlock recovery when `qwen3.5:4b` is stuck after 2 failed attempts (with a strict `num_predict` token cap so it cannot loop indefinitely).
- Implement Qwen3/3.5 defensive parsers (from FreeFall `commands.py`/`providers/base.py` and OpenJarvis `engine/ollama.py`):
  - Strip any stray `<think>...</think>` blocks.
  - Reject degenerate control-token-only tool arguments (e.g., `{"command": "/no_think"}`).
  - Recover cleanly from Ollama's occasional Qwen XML tool-call parser error with a single automatic retry.
  - Parse bare JSON tool calls if Qwen emits them as plain text (OpenUltron `_bare_call` pattern).

### 6. Action Feedback Loops & Checked `"Done."` Verification
- Feed rich, crisp **post-action observation deltas** back to Qwen after every GUI/browser action:
  - Good: `{"ok": true, "method": "ax-press", "delta": "window_changed", "summary": "New tab opened; 12 new elements", "dialogs": []}`
  - Bad/No-op: `{"ok": true, "method": "cg-click", "delta": "no_change", "summary": "Screen and AX tree unchanged after 1.5s"}`
- If Qwen returns a final text answer claiming success right after a `no_change` or `ok: false` step, the deterministic **Verifier** rejects the answer and sends one focused correction turn: *"The previous action did not change the screen or failed. Inspect the current state and either recover or clearly explain why it could not be completed."*

### 7. Targeted Error Detection & Recovery Escalation Ladder
When a step fails, execute a deterministic 4-rung recovery ladder instead of repeating the same call:
1. **Rung 1 (Stale/Disabled AX Element):** Re-snapshot AX table automatically → re-prompt `4b` with fresh `#N` table and specific recovery hint (`"Element #4 moved or disappeared; pick from refreshed table"`).
2. **Rung 2 (AX Unresponsive / Unlabeled Control):** Capture redacted screenshot + Set-of-Mark overlay → invoke `qwen3.5:4b` vision (`norm1000` or SoM ID).
3. **Rung 3 (Loop / Deadlock Detected by `LoopGuard`):** Unload `qwen3.5:4b` (`keep_alive=0`), load **`qwen3.5:9b`** once for a single diagnosis/replan turn with the compressed action ledger, then unload `9b` or finish the task.
4. **Rung 4 (Unrecoverable / Permission Denied / Blocked):** Abort gracefully, release all held input, log trajectory, and report exact verified state to the user.

### 8. Model-Independent Computer-Use Interface
To guarantee we can swap `qwen3.5:4b` for a future Qwen 4, Llama, Gemma, Apple Foundation Model, or cloud provider without rewriting a single tool or orchestrator line:

```python
class ModelAdapter(Protocol):
    model_id: str
    coordinate_space: Literal["norm1000", "pixels"]
    supports_vision: bool
    supports_tools: bool

    def generate(self, req: ModelRequest) -> ModelResponse: ...
    def unload(self) -> None: ...


class ComputerEnvironment(Protocol):
    def observe(self, *, include_image: bool = False, app_name: str | None = None) -> ScreenObservation: ...
    def act(self, action: ComputerAction) -> ActionOutcome: ...
    def wait_for_settle(self, before: ScreenObservation, timeout_s: float = 2.0) -> StateDelta: ...
    def emergency_stop(self) -> None: ...
```
- **Model-specific quirks live ONLY inside `ModelAdapter`** (`think=False`, `norm1000` vs `pixels` coordinate conversion, `<think>` stripping, Ollama `/api/chat` vs OpenAI `/v1/responses` image encoding).
- **OS-specific quirks live ONLY inside `ComputerEnvironment`** (`operator-desktop` Swift helper on macOS, Playwright for web, mock fixture for offline unit/eval tests!).
- The Orchestrator, Planner, Policy Engine, Verifier, and Benchmark Suite talk **exclusively** to these two clean protocols.

### 9. Evaluation-Driven Prompt & Tool Iteration (Not Guesswork)
Adopt FreeFall's disciplined A/B benchmarking workflow (`benchmarks/latency/planner-prompt-ab.json`) + OpenJarvis's `TraceStore`:
- Never edit a prompt or tool description without re-running the benchmark suite before and after.
- Log every failure mode (wrong tool, wrong `#N`, premature `"done"`, `no_change`, refusal) into SQLite traces to pinpoint whether a fix belongs in a **tool description**, **AX filter**, **instant lane**, or **recovery hint**.

### 10. When (and Only When) to Consider Fine-Tuning / LoRA Later
Only consider LoRA fine-tuning (e.g., MLX LoRA on Apple M5, which runs natively on Apple Silicon far cleaner than `bitsandbytes` CUDA!) **after**:
1. Tiers 1–3 perception, verification, and the full 12-task benchmark suite are built and measured;
2. `qwen3.5:4b` plateaus below the `85%` completion target specifically due to **model reasoning/selection errors** (not missing tools or AX bugs); and
3. OPERATOR has collected ≥500 verified, secret-scrubbed real trajectories from its own `TraceStore` (optionally distilled from `qwen3.5:9b` or a teacher model on failed tasks).
