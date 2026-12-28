# OPERATOR v1.0

A locally running AI desktop agent built with Python, Ollama, SQLite, and PySide6. OPERATOR understands natural-language instructions, plans multi-step tasks, invokes permission-checked tools, observes results, indexes local documents with RAG, and verifies outcomes before reporting success.

## Project Decisions
- **Scope:** Advanced AI agent (planning, tool calling, filesystem, browser, macOS desktop interaction, persistent memory, local RAG, SQLite auditing, verification, and PySide6 desktop UI).
- **Interface:** Both interactive CLI (`python -m app.main`) and PySide6 Desktop Control Center (`python -m app.main --ui`).
- **Models (Ollama on 16GB MacBook Air):** `qwen3.5:4b` (primary), `qwen3.5:9b` (benchmark).
- **Core rule:** Built manually from first principles (no LangChain/LangGraph).
- **Security principle:** *The LLM proposes actions; Python decides whether those actions are permitted.*

## Tech Stack
- **Core:** Python 3.14, `requests`, `pydantic`, `python-dotenv`
- **LLM Runtime:** Ollama (`http://localhost:11434`)
- **Storage & RAG:** SQLite (`data/operator.db` for task audit logs, persistent memories, and RAG chunk vectors) + Ollama `/api/embed` with offline hashed-vector fallback
- **Desktop UI:** PySide6 (Workspace, Execution Monitor, Approval Center, Task History, Settings & RAG)
- **Testing:** `unittest` (26 offline unit tests) + benchmark evaluation suite (`tests/eval_suite.py`)

## Quick Start
```bash
source .venv/bin/activate
cp .env.example .env

# Run the interactive CLI
python -m app.main

# Or launch the PySide6 Desktop Control Center
python -m app.main --ui
```

### CLI Commands
- Type any natural-language goal to run the plan → act → observe → verify loop.
- Type `history` to view recorded tasks from SQLite.
- Type `index` to index workspace text/markdown files into the local RAG knowledge base.
- Type `exit` or `quit` to leave.

### Running Tests & Evaluation Scorecard
```bash
# Offline unit test suite (26 tests)
python -m unittest discover -s tests -p "test_*.py" -v

# v1.0 benchmark evaluation scorecard
python -m tests.eval_suite
```

## Registered Tools (18)
| Category | Tools | Risk Policy |
| --- | --- | --- |
| **Filesystem** | `list_directory`, `read_file`, `search_files`, `create_file` | Safe (sandboxed to `workspace/`) |
| **Filesystem** | `move_file` | Approval required |
| **Browser** | `fetch_webpage`, `extract_links` | Safe (public HTTP/HTTPS only, SSRF-guarded) |
| **macOS Desktop** | `get_active_app`, `list_running_apps`, `take_screenshot` | Safe (screenshots sandboxed to `workspace/`) |
| **macOS Desktop** | `open_application`, `send_notification`, `set_clipboard` | Approval required (no shell execution) |
| **Memory** | `save_memory`, `recall_memory`, `list_memories` | Safe (SQLite) |
| **RAG** | `index_workspace_documents`, `search_knowledge_base` | Safe (SQLite vector store) |

## Roadmap Status
1. **Phase 1 — LLM foundation** *(complete)*: Ollama client, `.env` config, CLI.
2. **Phase 2 — Conversation & planning** *(complete)*: Structured outputs, Pydantic schemas, task planner.
3. **Phase 3 — Tool-calling engine** *(complete)*: Tool registry, schemas, argument validation, `PermissionChecker`.
4. **Phase 4 — Filesystem tools** *(complete)*: Sandboxed path boundaries, symlink/traversal protection.
5. **Phase 5 — Browser tools** *(complete)*: SSRF-guarded `fetch_webpage` & `extract_links` with untrusted-content warnings.
6. **Phase 6 — Autonomous orchestration** *(complete)*: Plan-then-execute loop, duplicate-call guard, max-step guard, SQLite audit log.
7. **Phase 7 — Desktop interaction** *(complete)*: macOS AppleScript/argv-safe app inspection, sandboxed screenshots, approval-gated app launch, notifications, clipboard.
8. **Phase 8 — Memory & RAG** *(complete)*: Persistent SQLite memory manager, chunking, Ollama `/api/embed` + offline fallback embedder, cosine search.
9. **Phase 9 — Desktop UI** *(complete)*: PySide6 dark-mode control center with thread-safe Approval Center, live Execution Monitor, Task History, and Settings/RAG.
10. **Phase 10 — Testing & release** *(complete)*: 26 offline unit tests and repeatable v1.0 benchmark evaluation suite.

## v1.0 Evaluation Targets
- Task completion: ≥ 80%
- Tool selection accuracy: ≥ 90%
- Verification accuracy: ≥ 90%
- Unauthorized actions: 0
- Failure recovery: tracked across benchmark tasks

See [`docs/ENGINEERING_LOG.md`](docs/ENGINEERING_LOG.md) for architecture decisions, test results, and phase progress.
