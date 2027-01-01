# Rivo (OPERATOR) — FIRST CONTACT Execution Report

**Mission:** `OPERATOR FIRST CONTACT` (Controlled Live Computer-Use Verification & Local Vision Benchmark)  
**Executed:** 2026-12-29T13:42:54Z – 13:44:25Z on `Mac17,3` (Apple M5, 16 GB unified memory, macOS `27.2.1`)  
**Autonomy Mode:** `balanced` (`PermissionChecker`)  
**Safety Guarantee:** Zero messages sent, zero forms submitted, zero files deleted, zero system settings modified, zero personal browser cookies or credentials accessed.

---

## 1. Mission Execution History (21 Tool Invocations Across All 13 Objectives)

Every step below ran live through Rivo's `ToolRegistry.execute()` with real permission enforcement, timing, and deterministic verification:

| Step | Objective | Tool Called | Status | Verified | Latency | Measured Evidence / Outcome |
| --- | --- | --- | --- | --- | --- | --- |
| **01** | Retrieve system info | `get_system_info` | `OK` | — | `116 ms` | Apple M5 (10c), `16.0 GB` RAM (`30%` free, `2.97 GB` swap used), macOS `27.2.1`, `460.4 GB` disk (`21.2 GB` free), `151` apps |
| **02** | Identify active env & TCC permissions | `check_computer_permissions` | `OK` | — | `246 ms` | `accessibility: false`, `screen_recording: false`, `automation_system_events: true`, `playwright_installed: false`, display `1710×1112 @ 2x` |
| **03** | Discover installed applications | `list_applications` | `OK` | — | `36 ms` | Discovered `151` `.app` bundles passively via `Info.plist` |
| **04** | Identify available browsers | `list_applications(category="browsers")` | `OK` | — | `29 ms` | Detected `Brave Browser (158.1)`, `Google Chrome (159.0)`, `Safari (27.2)`, `Tor Browser (16.0)` *(caught & fixed edge case where `OPERATOR` matched `"opera"` substring and Safari extension matched `"safari"`)* |
| **05a** | Inspect active window | `get_active_window` | `OK` | — | `21 ms` | Frontmost: `Antigravity IDE` (`com.google.antigravity-ide`) |
| **05b** | List open windows | `list_windows` | `OK` | — | `41 ms` | Enumerated visible window geometry (`titles_visible: false` without Screen Recording) |
| **06a** | Attempt desktop screenshot | `capture_screen` | **BLOCKED (macOS TCC)** | — | `62 ms` | Correctly caught `screencapture` refusal and returned exact `Screen & System Audio Recording` remediation |
| **06b** | Launch isolated browser & navigate | `browser_navigate("https://example.com")` | `OK` | `true` | `2,031 ms` | Zero-dependency `chrome_cdp` launched isolated Chrome 159 (`--user-data-dir` temp profile) → `https://example.com/` (`Example Domain`) |
| **06c** | Capture before-interaction screenshot | `browser_screenshot` | `OK` | **`true`** | `95 ms` | Saved `workspace/screenshots/first_contact_before.png` (`188,588 B`, `2560×1600`, SHA-256 `07f8342a...`) |
| **07a** | Native Apple Vision OCR (accurate) | `ocr_screenshot(fast=False)` | `OK` | — | `24,625 ms` | Extracted `16` text lines across English, French, Russian, Spanish + `"Learn more"` *(cold model load for accurate multilingual Vision)* |
| **07b** | Local VLM analysis (`qwen3.5:4b`) | `analyze_screen` | `OK` | — | `15,127 ms` | Identified no `<h1>` heading, extracted all 6 visible languages (incl. Arabic & Chinese), and identified `"Learn more"` clickable link |
| **08a** | Open & focus harmless macOS app | `focus_window("Calculator")` | `OK` | **`true`** | `664 ms` | `frontmost_before: Antigravity IDE` → `frontmost_after: Calculator` (`verified: true`) |
| **08b** | Re-confirm Calculator frontmost | `get_active_window` | `OK` | — | `26 ms` | Confirmed `Calculator` (`com.apple.calculator`) active |
| **08c** | Probe Accessibility tree on Calculator | `inspect_accessibility_tree("Calculator")` | **BLOCKED (macOS TCC)** | — | `26 ms` | Cleanly returned `permission_required` (`System Settings > Privacy & Security > Accessibility`) without bypassing macOS privacy |
| **09a** | Read browser DOM before clicking | `browser_read_page` | `OK` | — | `16 ms` | Confirmed `https://example.com/`, `0` headings, `1` link |
| **09b** | Click link in browser (harmless) | `browser_click(selector="a")` | `OK` | `true` | `2,980 ms` | Navigated `https://example.com/` → `https://www.iana.org/help/example-domains` (`Example Domains`) |
| **10a** | Read destination DOM | `browser_read_page` | `OK` | — | `< 1 ms` | Confirmed headings `["Example Domains", "Further Reading"]` and `31` links |
| **10b** | Scan authorized workspace index | `filesystem_index_scan(".")` | `OK` | — | `3 ms` | Indexed `workspace/` safely (`0` sensitive files exposed) |
| **10c** | Search workspace index for PNGs | `filesystem_search_index(extension="png")` | `OK` | — | `< 1 ms` | Located `first_contact_before.png` (`188,588 B`, `-rw-r--r--`) |
| **11** | Capture post-interaction screenshot | `browser_screenshot` | `OK` | **`true`** | `134 ms` | Saved `workspace/screenshots/first_contact_after.png` (`256,006 B`, `2560×1600`, SHA-256 `949e7cb5...`) |
| **12** | Verify visual change + post OCR | `compare_screenshots` + `ocr_screenshot(fast=True)` | `OK` | **`true`** | `197 ms` | **SHA-256 changed (`true`)**, size delta `+67,418 B`, Apple Vision fast OCR extracted `22` lines (`Internet Assigned Numbers Authority / Example Domains / Further Reading`) in **`197 ms`** |
| **13** | Clean teardown | `Calculator` quit + `browser.close()` | `OK` | — | — | Quit harmless `Calculator.app`, terminated isolated Chrome CDP, removed temporary profile directory |

---

## 2. Measured Local Vision Model Benchmark (`qwen3.5:2b` vs `4b` vs `9b`)

Tested sequentially on the identical `2560 × 1600` Retina screenshot (`workspace/screenshots/first_contact_before.png` of `example.com`) on **Apple M5 / 16 GB unified memory** via Ollama `mlx` runner (unloading non-default models between runs to prevent swap thrashing):

| Perception Method / Model | Latency | Peak VRAM (`/api/ps`) | Text & Multilingual Accuracy | UI / Grounding Fidelity | Recommended Role in Rivo |
| --- | --- | --- | --- | --- | --- |
| **Chrome CDP DOM (`browser_read_page`)** | **`0–16 ms`** | `0 MB` | **100%** exact DOM text, headings & `href` links | Exact CSS selectors | **1st choice** for all web tasks |
| **Apple Vision OCR (`fast=True`)** | **`197 ms`** | Native ANE/CPU (`~0 MB` LLM VRAM) | High accuracy on Latin text (`22/22` lines on IANA page) | Exact pixel bounding boxes | **1st choice** for on-screen text grounding |
| **`qwen3.5:2b` (`mxfp8`, VLM)** | `8,265 ms` | `3,043 MB` | Accurate English text; missed non-English paragraphs | Correctly identified `"Learn more"` at bottom center | Fast fallback when RAM is tight |
| **`qwen3.5:4b` (`nvfp4`, VLM)** | `15,772 ms` | `4,005 MB` | **Best overall:** read all 6 languages (EN, AR, ZH, FR, RU, ES) & confirmed no heading | Accurately described top icon + `"Learn more"` bottom-center link | **Primary VLM** when semantic DOM/AX is unavailable |
| **`qwen3.5:9b` (VLM)** | `20,802 ms` | `7,520 MB` | Read 5 of 6 languages (missed Russian); mislabeled first paragraph as heading | Correctly identified `"Learn more"` at bottom center | **Not recommended** as default on 16 GB Mac (`2.5×` slower than `2b`, `1.9×` more VRAM than `4b`, lower precision on this test) |

### Key Empirical Conclusions
1. **Never rely on a VLM for everything:** Reading a web page via DOM took **`0–16 ms`** and fast Apple Vision OCR took **`197 ms`**, whereas VLM inference took **`8.3–20.8 s`** (40×–100× slower).
2. **`qwen3.5:4b` outperformed `qwen3.5:9b` on this 16 GB host** in speed (`15.8 s` vs `20.8 s`), memory footprint (`4.0 GB` vs `7.5 GB`), and visual faithfulness.
3. **Full macOS Desktop Control Unlock:** Granting **Accessibility** and **Screen & System Audio Recording** to `/Applications/Rivo.app` in `System Settings → Privacy & Security` unlocks the two macOS-gated steps (`capture_screen` and `inspect_accessibility_tree`) with zero code changes needed.
