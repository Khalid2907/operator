# OPERATOR — Engineering Log

Tracks architecture decisions, modules built, concepts learned, tests run, bugs fixed, and next steps.

## 2026-12-27 — Spec Lock-In & Phase 1 Upgrade

### Decisions Locked
- **Target product:** OPERATOR v1.0 — advanced local AI desktop agent.
- **Hardware constraint:** 16GB RAM MacBook Air → start with `qwen3.5:4b`, benchmark `qwen3.5:9b`, avoid running multiple large models simultaneously.
- **UI choice:** `PySide6` (keeps stack in Python) after the agent engine is working.
- **Security model:** LLM proposes actions; Python application enforces permissions and approvals.
- **Documentation:** Keep `README.md` as the spec overview and this file as the running engineering log.

### Environment Verified
- Python `3.14.10` in `.venv` (`~/khalid-ai/operator`)
- Installed packages: `requests`, `pydantic`, `python-dotenv` (frozen in `requirements.txt`)
- Local Ollama models verified via API: `qwen3.5:4b`, `qwen3.5:2b`, `qwen3.5:9b`, `deepseek-coder-v2:latest`

### Modules Implemented
- `.env.example`: `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_TIMEOUT`.
- `app/llm/ollama_client.py`: Added `chat_messages(messages, *, think=None)` for full message history (`system`/`user`/`assistant`/`tool`) and kept `chat()` as a single-turn wrapper.
- `app/main.py`: Interactive multi-turn CLI with `SYSTEM_PROMPT`, `load_dotenv()`, in-memory `history`, `reset`, and `exit`/`quit`.

### Concepts Covered
- HTTP `POST /api/chat` vs `GET` for sending JSON payloads
- Message roles (`system`, `user`, `assistant`) and multi-turn context management
- RAG overview (chunking → embeddings → vector DB → retrieval → grounded answer) vs fine-tuning

### Verification Pending
- Run `cp .env.example .env && python -m app.main`, verify multi-turn recall and `reset`, and record latency for `qwen3.5:4b`.

### Next Up (Phase 2 — Intelligence Layer)
- Create `app/llm/schemas.py` with Pydantic models for structured task plans (`PlanStep`, `ExecutionPlan`).
- Create `app/llm/prompts.py` for versioned system/planner prompts.
- Implement `app/agent/planner.py` using Ollama's structured JSON output (`format` schema) + Pydantic validation.
