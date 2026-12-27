# OPERATOR v1.0

A locally running AI desktop agent built with Python and Ollama. OPERATOR understands natural-language instructions, plans multi-step tasks, invokes permission-checked tools, observes results, and verifies outcomes before reporting success.

## Project Decisions
- **Scope:** Advanced AI agent (planning, tool calling, filesystem, browser, desktop automation, memory, RAG, verification).
- **Interface:** CLI/engine first; desktop UI (`PySide6`) in Phase 9.
- **Models (Ollama on 16GB MacBook Air):** `qwen3.5:4b` (primary), `qwen3.5:9b` (benchmark).
- **Core rule:** Build the core architecture manually first (no LangChain/LangGraph initially).
- **Security principle:** *The LLM proposes actions; the application decides whether those actions are permitted.*

## Tech Stack
- **Core:** Python 3.14, `requests`, `pydantic`, `python-dotenv`
- **LLM Runtime:** Ollama (`http://localhost:11434`)
- **Automation (planned):** Playwright (browser), AppleScript + macOS Accessibility APIs (desktop), OpenCV + OCR (vision)
- **Storage & RAG (planned):** SQLite, ChromaDB or FAISS
- **UI & Testing (planned):** PySide6, `pytest`, FastAPI (when needed)

## Quick Start
```bash
source .venv/bin/activate
cp .env.example .env
python -m app.main
```

In the CLI:
- Type any prompt to chat across multiple turns.
- Type `reset` to clear conversation history.
- Type `exit` or `quit` to leave.

## Security Policy (Default)
| Operation | Policy |
| --- | --- |
| Search / read approved folders | Allowed |
| Browse public websites | Allowed |
| Create files in workspace | Allowed |
| Move files | Approval initially |
| Delete files / send email / purchase / system settings | Explicit approval |
| Arbitrary shell commands | Blocked by default |

## Roadmap
1. **Phase 1 — LLM foundation** *(complete / ready to test)*: Ollama client, `.env` config, multi-turn CLI.
2. **Phase 2 — Conversation & planning** *(next)*: Structured outputs, Pydantic schemas, task planner.
3. **Phase 3 — Tool-calling engine**: Tool registry, schemas, argument validation.
4. **Phase 4 — Filesystem tools**: Safe path boundaries, search, read, create, organize.
5. **Phase 5 — Browser automation**: Playwright navigation and extraction.
6. **Phase 6 — Autonomous orchestration**: Observe → reason → plan → act → verify loop.
7. **Phase 7 — Desktop interaction**: macOS Accessibility APIs, AppleScript, screenshots.
8. **Phase 8 — Memory & RAG**: Embeddings, vector search, persistent task history.
9. **Phase 9 — Desktop UI**: PySide6 workspace, execution monitor, approvals, settings, history.
10. **Phase 10 — Testing & release**: Evaluation suite, logging, packaging, documentation.

## v1.0 Evaluation Targets
- Task completion: ≥ 80%
- Tool selection accuracy: ≥ 90%
- Verification accuracy: ≥ 90%
- Unauthorized actions: 0
- Failure recovery: tracked across benchmark tasks

See [`docs/ENGINEERING_LOG.md`](docs/ENGINEERING_LOG.md) for architecture decisions, test results, and phase progress.
