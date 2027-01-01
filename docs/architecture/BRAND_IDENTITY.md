# Rivo — Brand Identity & Visual System

## 1. Brand Concept: *Precision Kinetic Signal*

Rivo is a calm, surgical, locally running macOS computer-use agent. Its visual identity rejects noisy purple-neon "generic AI chatbot" clichés in favor of **Apple-grade obsidian precision, clear elevation hierarchy, and semantic signal accents**:

- **The Monogram Mark (`assets/brand/rivo-mark.svg`, `assets/brand/rivo-app-icon.svg`):**
  - Constructed on a `512 × 512` geometric grid with uniform `46 px` circular-capped strokes.
  - **Ice Silver Pillar & Bowl (`#FFFFFF → #B8C5D9`):** Anchors stability, structure, and local system reliability.
  - **Kinetic Signal Leg (`#34D399 → #10B981 → #06B6D4`):** Forms both the forward diagonal of **"R"** and a precision cursor/execution vector.
  - **Focal Resonance Node (`#22D3EE`):** Asymmetric top-right signal point representing live voice wake (`"Hey Rivo"`) and active on-screen presence.

---

## 2. Color Tokens (`app/ui/theme.py`)

### Obsidian Surface Hierarchy (4 Tiers)
| Token | Hex | Role |
| --- | --- | --- |
| `bg_canvas` | `#0A0C10` | Deepest window backdrop |
| `bg_sidebar` | `#0E1117` | Persistent left navigation rail |
| `bg_surface` | `#131720` | Primary panel, workspace & card surfaces |
| `bg_elevated` | `#191F2C` | Interactive controls, inputs, hover surfaces |
| `bg_inset` | `#0C0F15` | Code blocks, terminal/tool trace wells |

### Borders & Typography
| Token | Hex | Role |
| --- | --- | --- |
| `border_subtle` | `#1E2534` | Structural panel & table dividers |
| `border_default` | `#283144` | Input frames, pill strokes, secondary buttons |
| `border_focus` | `#10B981` | Active command composer focus ring |
| `text_primary` | `#F3F6FA` | Primary headings, user messages, key values |
| `text_secondary` | `#9BA6BC` | Subtitles, metadata, inactive navigation |
| `text_muted` | `#636E85` | Telemetry footnotes, placeholders |

### Semantic Signal States
Every accent color maps to **one unambiguous system state** across the Control Center, Floating Voice HUD, Screen Overlay, and macOS Menu Bar icon:

| State | Token | Hex | Meaning |
| --- | --- | --- | --- |
| **Voice Active / Ready / User Control** | `signal_mint` | `#10B981` | Listening, wake ready, verified success, user handoff takeover |
| **Speaking / Visual Guidance** | `flow_cyan` | `#06B6D4` | TTS speaking, non-destructive `annotate_screen` highlights, code spans |
| **Autonomous Agent Acting** | `deep_focus` | `#6366F1` | Thinking, planning, or actively controlling the screen |
| **Approval Required / Attention** | `signal_amber` | `#F59E0B` | Explicit permission gate, semantic UI risk escalation, missing TCC grant |
| **Danger / Stop / Blocked** | `signal_rose` | `#F43F5E` | Stop task, deny action, policy block, error state |

---

## 3. Typography & Layout Rhythm
- **Display & UI:** `SF Pro Display` / `SF Pro Text` (`-apple-system`, fallback `Inter`, `Helvetica Neue`).
- **Technical / Telemetry / Code:** `SF Mono` / `JetBrains Mono` / `Menlo`.
- **Spacing Grid:** `4 px` base unit (`8 / 12 / 16 / 20 px` rhythm).
- **Corner Radii:** `6 px` badges/inline code · `8 px` buttons/inputs · `10–12 px` cards/containers · `26 px` Floating Voice HUD pill · `104 / 512` macOS squircle app tile.

---

## 4. Brand Assets

| File | Purpose |
| --- | --- |
| `assets/brand/rivo-app-icon.svg` | Master 512×512 macOS squircle app icon |
| `assets/brand/rivo-mark.svg` | Transparent geometric monogram mark for UI & HUD |
| `assets/brand/rivo-wordmark-dark.svg` | Horizontal dark-mode README / hero lockup |
| `assets/brand/rivo-wordmark-light.svg` | Horizontal light-mode README / hero lockup |
| `assets/brand/rivo-icon-512.png` | Rasterized 512×512 preview icon |
| `assets/brand/Rivo.icns` | Compiled multi-resolution macOS bundle icon (`16px–1024px`) |
