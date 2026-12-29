# Rivo (OPERATOR) — Device Resource Inventory

**Discovery Tool:** [system_info.py](file:///Users/khalid/khalid-ai/operator/app/computer/system_info.py) & [fs_index.py](file:///Users/khalid/khalid-ai/operator/app/computer/fs_index.py)  
**Privacy Policy:** Metadata-only discovery during reconnaissance. No applications were launched during enumeration; no credentials, browser cookies, SSH keys, keychains, or private file contents were read or recorded.

---

## 1. Installed Applications Inventory (`150+` `.app` Bundles Discovered)

Discovered passively by scanning `/Applications`, `/System/Applications`, `/System/Applications/Utilities`, and `~/Applications` and parsing `Contents/Info.plist`:

| Category | Representative Installed Applications | Primary Automation Interface |
| --- | --- | --- |
| **Browsers (4)** | `Safari`, `Google Chrome (159.0.8154.113)`, `Brave Browser`, `Tor Browser` | Isolated Chrome CDP / Playwright (`channel="chrome"`), Safari/Chrome AppleScript tab control |
| **Development** | `Visual Studio Code`, `Cursor`, `Antigravity IDE`, `Xcode`, `PyCharm`, `Android Studio`, `Arduino IDE`, `Terminal`, `Docker`, `Script Editor`, `UTM`, `VirtualBox`, `Wireshark`, `Burp Suite`, `OpenCode` | AXUIElement, AppleScript, workspace filesystem tools |
| **Design & Media** | `Figma`, `Adobe Lightroom`, `Affinity`, `Blender`, `DaVinci Resolve`, `CapCut`, `Logic Pro Creator Studio`, `Font Book`, `Digital Color Meter`, `Preview`, `QuickTime Player`, `VLC`, `Spotify`, `Music`, `Photos` | AXUIElement + Vision OCR / VLM coordinate fallback for canvas apps |
| **Productivity** | `Notion`, `Notes`, `Calendar`, `Reminders`, `Freeform`, `TextEdit`, `Stickies`, `Journal`, `Microsoft Word`, `Microsoft Excel`, `Microsoft PowerPoint`, `Google Docs/Sheets/Slides`, `Grammarly Desktop`, `Calculator` | AXUIElement (high semantic fidelity on native Cocoa apps) + AppleScript |
| **Communication** | `WhatsApp`, `Telegram`, `Discord`, `Messages`, `Mail`, `Microsoft Outlook`, `FaceTime`, `Phone` | **Sensitive:** Read/observe only unless explicitly authorized; never auto-send messages |
| **AI Assistants & Agents** | `Rivo`, `OPERATOR`, `Ollama`, `ChatGPT`, `Claude`, `Gemini`, `Copilot`, `Grok`, `OpenJarvis`, `Freefall`, `OpenClaw`, `DeepSeek Harness`, `Wisper AI`, `Siri` | Co-resident tools; avoid conflicting hotkey bindings |
| **File Management** | `Finder`, `Google Drive`, `LocalSend`, `Free Download Manager` | Sandboxed workspace filesystem controller + `FilesystemIndex` |
| **System Utilities** | `System Settings`, `Activity Monitor`, `Disk Utility`, `Console`, `Shortcuts`, `Automator`, `Screenshot`, `Passwords`, `Time Machine`, `AirPort Utility`, `Mission Control` | `Passwords` and `System Settings` modifications remain policy-restricted |

---

## 2. Browser Resources & Automation Readiness

| Browser | Installed | Automation Strategy | Isolation Guarantee |
| --- | --- | --- | --- |
| **Google Chrome** | Yes (`v159.0.8154.113`) | **Active (`chrome_cdp`)** via [cdp.py](file:///Users/khalid/khalid-ai/operator/app/computer/cdp.py), plus Playwright `channel="chrome"` when installed | Spawns fresh temp `--user-data-dir` per session; deleted on `close()`. Never reads personal cookies, saved logins, or history |
| **Brave Browser** | Yes | Automatic Chromium CDP fallback candidate | Same ephemeral profile isolation |
| **Safari** | Yes | AppleScript tab creation (`open_browser_tab`) | Never reads cookies or Keychain passwords |
| **Tor Browser** | Yes | Excluded from automated agent control | Preserves user privacy isolation |

---

## 3. Filesystem Structure & Safe Indexing Boundary

### Standard User Directories Detected (Counts Only — Contents Not Indexed by Default)

| Directory | Entries Detected | Default Rivo Indexing Policy |
| --- | --- | --- |
| `~/khalid-ai/operator/workspace` | Active sandbox | **Authorized by default** for `filesystem_index_scan` & file tools |
| `~/Desktop` | `19` entries | Not indexed until explicitly added to `authorized_roots` |
| `~/Documents` | `11` entries | Not indexed until explicitly added to `authorized_roots` |
| `~/Downloads` | `57` entries | Not indexed until explicitly added to `authorized_roots` |
| `~/Pictures` | `12` entries | Not indexed until explicitly added to `authorized_roots` |
| `~/Movies` | `5` entries | Not indexed until explicitly added to `authorized_roots` |
| `~/Music` | `9` entries | Not indexed until explicitly added to `authorized_roots` |
| `~/khalid-ai` | `1` entry (`operator`) | Repo directory; avoid scanning `.git` / `.venv` / `data/` |
| `~/n8n` | `3` entries | Local workflow automation directory (excluded unless authorized) |

### Explicit Filesystem Indexer Exclusions (`app/computer/fs_index.py`)
`FilesystemIndex` enforces deterministic exclusions before reading metadata or text previews:
- **Excluded directories:** `.ssh`, `.gnupg`, `.aws`, `.kube`, `.azure`, `.gcloud`, `.docker`, `.password-store`, `Keychains`, `Cookies`, `Local Storage`, `IndexedDB`, `Application Support`, `Library`, `.git`, `.venv`, `node_modules`, `__pycache__`, `.Trash`.
- **Excluded extensions:** `.pem`, `.key`, `.p12`, `.pfx`, `.jks`, `.kdbx`, `.keychain`, `.keychain-db`, `.ovpn`, `.netrc`.
- **Excluded filename patterns:** `.env`, `id_rsa`, `id_ed25519`, `credentials`, `secret`, `token`, `password`, `passwd`, `cookies`, `login data`, `local state`, `web data`, `keychain`, `bank_statement`, `tax_return`, `credit_card`.
- **Symlink guard:** Symlinked directories and files are skipped to prevent escaping authorized roots.
- **Indexed schema (`fs_index` SQLite WAL table):** `path`, `filename`, `extension`, `file_type`, `size_bytes`, `modified_at`, `parent_dir`, `permissions`, `content_preview` (UTF-8 text files ≤ `512 KB`, capped at `16 KB`), `indexed_at`.
- **Supported search queries:** `filename`, `extension`, `directory`, `content_query`, `keywords`, `modified_since`.

---

## 4. Application & System Resource APIs

| Resource | Mechanism Implemented in Rivo | Live Status |
| --- | --- | --- |
| **App launch & focus** | `NSRunningApplication.activate` (`rivo-computer activate`) + `open -a` fallback | Working immediately |
| **Visible app enumeration** | `NSWorkspace.shared.runningApplications` (`rivo-computer apps`) & `lsappinfo` | Working immediately |
| **Window enumeration** | `CGWindowListCopyWindowInfo` (`rivo-computer windows`) | Geometry & owning apps work immediately; window titles require macOS Screen Recording |
| **Accessibility UI tree** | `AXUIElementCopyAttributeValue` (`rivo-computer tree` / `find` / `press` / `set_value`) | Implemented & compiled; gated by macOS Accessibility TCC (`accessibility: false` until granted) |
| **Screen & window capture** | `screencapture -x [-l window_id \| -R x,y,w,h]` + SHA-256 diffing | Implemented; gated by macOS Screen Recording TCC (`screen_recording: false` until granted) |
| **OCR text & bounding boxes** | Apple `Vision` (`VNRecognizeTextRequest`, `en-US` + `ar-SA`) | Working immediately on any captured PNG |
| **System resource telemetry** | `sysctl`, `vm_stat`, `memory_pressure`, `os.getloadavg`, `ps`, `shutil.disk_usage` | Working immediately (`< 120 ms`) |
