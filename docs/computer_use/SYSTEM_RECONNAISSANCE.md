# Rivo (OPERATOR) — Host System Reconnaissance

**Captured:** 2026-12-29 (local live measurement via `sysctl`, `sw_vers`, `vm_stat`, `df`, `system_profiler`, `ollama`, and `rivo-computer`)  
**Scope:** Read-only reconnaissance; zero system settings modified, zero processes terminated, zero credentials exposed.

---

## 1. Hardware Profile

| Component | Measured Value | Engineering Implication for Computer Use |
| --- | --- | --- |
| **Mac Model** | `Mac17,3` (MacBook Air) | Fanless Apple Silicon laptop — keep sustained GPU/NPU thermal load bounded |
| **CPU** | Apple M5 (`arm64`), **10 cores** (`4` performance + `6` efficiency) | Fast Swift native AX/OCR execution (`< 100 ms` per action) |
| **GPU** | Apple M5 integrated, **8 GPU cores** | Runs Ollama via Apple **MLX** backend (`runner: "mlx"`) |
| **Unified Memory** | **16.0 GB** (`17,179,869,184` bytes) | Hard ceiling: avoid keeping >1 model loaded simultaneously; prefer `qwen3.5:4b` (`~4.35 GB` VRAM) over `9b` (`~7.3 GB`) during heavy desktop multitasking |
| **Memory Snapshot** | `33%` system-wide memory free (`16,384`-byte pages; ~`6.0 GB` wired, ~`2.5 GB` active) | Healthy baseline, leaving ~`5–6 GB` headroom for local inference + isolated Chromium |
| **Primary Display** | Built-in Liquid Retina, `2560 × 1664` native pixels (`1710 × 1112` logical points @ `2.0x` Retina scale) | Accessibility frames & CoreGraphics mouse clicks use **logical points (`1710 × 1112`)**; Vision OCR pixel boxes use **Retina pixels (`2x`)** — coordinate conversion must divide OCR pixel coords by `scale` |
| **Storage Capacity** | `460 GiB` total (`393 GiB` used on `/System/Volumes/Data`, **`21 GiB` free — 96% full**) | **Critical operational constraint:** Do NOT download multi-hundred-MB Playwright browser binaries or extra multi-GB LLMs. Drive already-installed system Chrome (`Google Chrome 159`) directly |
| **Mounted Volumes** | `Macintosh HD`, `Recovery` (no external volumes attached) | Index only explicitly authorized local roots |

---

## 2. Operating System & Automation Interfaces

| Layer | Measured State | Notes |
| --- | --- | --- |
| **OS Version** | `macOS 27.2.1` (Build `26B131`, `arm64-apple-darwin26.0`) | Native Apple Silicon runtime |
| **Default Shell** | `/bin/zsh` (`zsh 5.9`) | Used for dev CLI; arbitrary shell execution remains blocked from agent tools |
| **Native Apple Frameworks** | `AppKit`, `ApplicationServices` (AXUIElement), `CoreGraphics` (CGEvent / CGWindowList), `Vision` (VNRecognizeTextRequest), `AVFoundation`, `Speech` | All compiled directly into `data/bin/rivo-computer` (`174 KB`) and `Rivo.app/Contents/MacOS/rivo-computer` with zero external downloads |
| **CLI Automation Utilities** | Installed: `swift`, `xcrun`, `osascript`, `shortcuts`, `screencapture`, `sips`, `mdfind`, `mdls`, `lsappinfo`, `open`, `pmset`, `networksetup`, `scutil` | Missing (not needed due to native Swift helper): `tesseract`, `cliclick`, `playwright` CLI |
| **AppleScript / System Events** | **Working** (`osascript` frontmost process check succeeded) | Useful fallback for Safari/Chrome tab management and safe app quits |
| **macOS Shortcuts CLI** | **Working** (`shortcuts list` accessible) | Available for future user-approved Shortcut workflows |
| **Network Status** | Active IPv4 interface (`en0`, reachable; DNS configured) | Private local IP intentionally omitted from public report |

---

## 3. Development Environment

| Tool / Runtime | Version / Status | Path / Details |
| --- | --- | --- |
| **Python (project venv)** | `Python 3.14.10` | `.venv/bin/python` (Homebrew `python@3.14` + `python@3.15` present) |
| **Installed Python Packages** | `pydantic 2.14.4`, `PySide6 6.12.1` (+ `WebEngine`), `requests 2.34.2`, `python-dotenv 1.2.5` | `playwright`, `pyautogui`, `pyobjc`, `opencv` not installed — solved cleanly via native Swift helper + zero-dependency Chrome CDP driver |
| **Git & GitHub CLI** | `git 2.54.0`, `gh` installed & authenticated | Global `user.name` & `user.email` configured (values & tokens redacted) |
| **Homebrew** | `Homebrew 7.0.22` (`74` installed formulae) | `/opt/homebrew/bin/brew` |
| **Docker** | `Docker 29.9.3`, `Docker Compose v5.7.1` | Available for future sandboxed execution |
| **Node.js** | `node v24.22.1`, `npm`, `npx` | Used for `pyright` static type verification |
| **Ollama Runtime** | `ollama 0.40.26` (`http://localhost:11434`, `mlx` runner) | Active & responsive |

### Local Ollama Models Inventory

| Model | Disk Size | Quantization | Capabilities | Context / Notes |
| --- | --- | --- | --- | --- |
| `qwen3.5:2b` | `2,973 MB` | `mxfp8` | `completion`, `vision`, `thinking`, `tools` | Fast multimodal lightweight option (`2.2B`) |
| `qwen3.5:4b` | `3,789 MB` | `nvfp4` | `completion`, `vision`, `thinking`, `tools` | Primary balanced default (`4.5B`, `~4.35 GB` VRAM loaded, `262k` context) |
| `qwen3.5:9b` | `7,285 MB` | default | `completion`, `vision`, `thinking`, `tools` | Higher-capacity option (`9.7B`); heavier RAM pressure on 16 GB host |
| `deepseek-coder-v2:latest` | `8,492 MB` | `Q4_0` | code completion | Specialized coding model; non-vision |

---

## 4. Key Reconnaissance Takeaways Driving Architecture

1. **Zero-Dependency Native Swift Helper (`rivo-computer`):** Replaces `pyobjc`, `pyautogui`, `cliclick`, and `tesseract` with a single `174 KB` compiled binary backed by Apple's `ApplicationServices` (AX), `CoreGraphics` (CGEvent), `AppKit`, and `Vision` (bilingual English/Arabic OCR).
2. **Disk-Safe Isolated Browser Automation (`Chrome CDP` + optional `Playwright`):** With only `21 GiB` free on disk, downloading a separate Playwright browser binary (~`400 MB+`) is unnecessary. Driving already-installed `/Applications/Google Chrome.app` (`v159.0.8154.113`) via an ephemeral `--user-data-dir` profile over `127.0.0.1` CDP gives full DOM/JS interaction + Retina screenshots with **zero** extra disk footprint and **zero** access to personal cookies or passwords.
3. **Strict macOS TCC Honesty:** `rivo-computer status` confirmed `accessibility: false` and `screen_recording: false` in the CLI host process; `screencapture` returned `could not create image from display` and `CGWindowList` hid window titles (`titles_visible: false`). Rivo detects and reports exact System Settings remediation instead of failing silently or bypassing macOS security.
