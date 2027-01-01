import argparse
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from pydantic import BaseModel, Field

from app.agent.context import ConversationBuffer
from app.agent.memory import MemoryManager, register_memory_tools
from app.agent.orchestrator import EventCallback, Orchestrator
from app.agent.planner import Planner
from app.computer.controllers import BrowserController, DesktopController
from app.computer.fs_index import FilesystemIndex
from app.computer.handoff import HandoffController
from app.computer.navigation_mode import NavigationController
from app.computer.native import NativeBridge
from app.computer.perception import PerceptionEngine
from app.computer.session_state import ComputerSessionState
from app.fs.scope import FileScope
from app.fs.transactions import TransactionStore
from app.integrations.calendar import CalendarService
from app.integrations.credentials import IntegrationCredentialStore
from app.integrations.gmail import GmailService
from app.integrations.google_oauth import GoogleOAuthClient, GoogleOAuthConfig
from app.llm.ollama_client import OllamaClient
from app.llm.prompts import ORCHESTRATOR_SYSTEM_PROMPT
from app.llm.router import ModelRouter
from app.personal_voice.engine import PersonalVoiceEngine, register_personal_voice_tools
from app.rag.embeddings import OllamaEmbedder
from app.rag.retrieval import KnowledgeBase, register_rag_tools
from app.security.permissions import PermissionChecker
from app.security.vault import PrivateVault
from app.skills.loader import SkillRegistry, register_skill_tools
from app.storage.database import TaskStore
from app.tools.browser import register_browser_tools
from app.tools.computer import register_computer_tools
from app.tools.desktop import register_desktop_tools
from app.tools.filesystem import register_filesystem_tools
from app.tools.integrations import register_integration_tools
from app.tools.registry import ToolRegistry, ToolSpec
from app.tools.router import ToolRouter
from app.voice.coordinator import VoiceSessionCoordinator
from app.voice.personality import VoicePersonalityStore


class _DiscoverToolsArgs(BaseModel):
    query: str = Field(
        ...,
        min_length=1,
        max_length=120,
        description="Short keyword or domain name (e.g. 'wifi', 'screenshot', 'browser', 'file delete') to load matching tools.",
    )


def build_runtime(
    *,
    model: str | None = None,
    base_url: str | None = None,
    timeout: int | None = None,
    workspace: Path | None = None,
    db_path: Path | None = None,
    permissions: PermissionChecker | None = None,
    on_event: EventCallback | None = None,
) -> dict[str, Any]:
    """Assemble the complete Rivo v2.0 runtime (used by both CLI and Desktop UI)."""
    load_dotenv()

    resolved_model = model or os.getenv("OLLAMA_MODEL", "qwen3.5:4b")
    resolved_url = base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    resolved_timeout = timeout or int(os.getenv("OLLAMA_TIMEOUT", "120"))
    embed_model = os.getenv("OLLAMA_EMBED_MODEL") or None
    resolved_workspace = workspace or Path(
        os.getenv("RIVO_WORKSPACE") or os.getenv("OPERATOR_WORKSPACE", "workspace")
    )
    vault = PrivateVault()
    vault.ensure_initialized()

    env_db = os.getenv("RIVO_DB_PATH") or os.getenv("OPERATOR_DB_PATH")
    resolved_db = db_path or (Path(env_db) if env_db else vault.db_path)

    env_mem_dir = os.getenv("RIVO_MEMORY_DIR")
    resolved_mem_dir = Path(env_mem_dir) if env_mem_dir else vault.personal_memory_dir

    client = OllamaClient(
        model=resolved_model,
        base_url=resolved_url,
        timeout=resolved_timeout,
    )
    planner = Planner(client=client)
    env_policy = os.getenv("RIVO_AUTONOMY_POLICY")
    policy_path = Path(env_policy) if env_policy else vault.policy_path
    checker = permissions or PermissionChecker(policy_file=policy_path)
    store = TaskStore(db_path=resolved_db)
    store.mark_stale_running_interrupted()
    memory = MemoryManager(db_path=resolved_db, memory_dir=resolved_mem_dir)
    personal_voice = PersonalVoiceEngine(
        db_path=vault.personal_voice_db_path,
        profile_path=vault.personal_voice_profile_path,
    )
    kb = KnowledgeBase(
        db_path=resolved_db,
        embedder=OllamaEmbedder(client=client, model=embed_model),
    )

    file_scope = FileScope.from_env(resolved_workspace)
    tx_store = TransactionStore(vault.root / "fs_transactions")
    model_router = ModelRouter(resolved_model, base_url=resolved_url)

    native = NativeBridge()
    perception = PerceptionEngine(resolved_workspace, native=native, ollama_client=client)
    desktop_ctrl = DesktopController(native=native)
    browser_ctrl = BrowserController(resolved_workspace, headless=True)
    fs_index = FilesystemIndex(db_path=resolved_db, authorized_roots=file_scope.roots)
    session_state = ComputerSessionState()
    handoff = HandoffController()
    navigation = NavigationController(initial_mode="background")
    handoff.set_navigation_controller(navigation)

    def _forward_overlay(ev: dict[str, Any]) -> None:
        if on_event is not None:
            on_event(ev)

    registry = ToolRegistry()
    organizer = register_filesystem_tools(
        registry,
        resolved_workspace,
        scope=file_scope,
        tx_store=tx_store,
    )
    register_browser_tools(registry)
    register_desktop_tools(registry, resolved_workspace)
    cua = register_computer_tools(
        registry,
        workspace_root=resolved_workspace,
        perception=perception,
        desktop=desktop_ctrl,
        browser=browser_ctrl,
        fs_index=fs_index,
        scope=file_scope,
        handoff=handoff,
        navigation=navigation,
        on_overlay=_forward_overlay,
    )
    register_memory_tools(registry, memory)
    register_personal_voice_tools(registry, personal_voice)
    register_rag_tools(registry, kb, resolved_workspace)

    google_store = IntegrationCredentialStore.for_vault(vault.root, "google")
    google_oauth = GoogleOAuthClient(GoogleOAuthConfig.from_env(), google_store)
    gmail_svc = GmailService(google_oauth)
    calendar_svc = CalendarService(google_oauth)
    integrations = register_integration_tools(
        registry,
        oauth=google_oauth,
        gmail=gmail_svc,
        calendar=calendar_svc,
    )

    repo_root = Path(__file__).resolve().parents[1]
    skills = SkillRegistry(
        search_dirs=[
            (repo_root / "skills", "bundled"),
            (vault.skills_dir, "private"),
        ]
    )
    register_skill_tools(registry, skills)

    tool_router = ToolRouter(registry, max_tools=int(os.getenv("RIVO_MAX_ROUTED_TOOLS", "14")))
    conversation = ConversationBuffer(max_turns=6)

    def _discover_tools(query: str) -> list[dict[str, str]]:
        return tool_router.search_tools(query, limit=8)

    registry.register(
        ToolSpec(
            name="discover_tools",
            description="Search and dynamically attach additional Rivo tools for another domain (e.g. wifi, screenshot, browser, files).",
            args_model=_DiscoverToolsArgs,
            handler=_discover_tools,
            risk_level="safe",
            permission_category="screen_observation",
        )
    )

    agent = Orchestrator(
        client=client,
        registry=registry,
        permissions=checker,
        system_prompt=ORCHESTRATOR_SYSTEM_PROMPT,
        planner=planner,
        store=store,
        memory=memory,
        personal_voice=personal_voice,
        skills=skills,
        session_state=session_state,
        handoff=handoff,
        perception=perception,
        tool_router=tool_router,
        model_router=model_router,
        conversation=conversation,
        on_event=on_event,
    )

    voice_personality_store = VoicePersonalityStore.for_vault(vault.root)
    voice_coordinator = VoiceSessionCoordinator(
        handoff=handoff,
        personality_store=voice_personality_store,
        run_goal=agent.run,
        cancel_agent=agent.cancel_current_task,
    )

    return {
        "model": resolved_model,
        "base_url": resolved_url,
        "timeout": resolved_timeout,
        "workspace": resolved_workspace,
        "db_path": resolved_db,
        "vault": vault,
        "file_scope": file_scope,
        "tx_store": tx_store,
        "organizer": organizer,
        "model_router": model_router,
        "skills": skills,
        "personal_voice": personal_voice,
        "client": client,
        "planner": planner,
        "permissions": checker,
        "store": store,
        "memory": memory,
        "kb": kb,
        "perception": perception,
        "desktop_ctrl": desktop_ctrl,
        "browser": browser_ctrl,
        "cua": cua,
        "fs_index": fs_index,
        "session_state": session_state,
        "handoff": handoff,
        "navigation": navigation,
        "oauth": google_oauth,
        "gmail": gmail_svc,
        "calendar": calendar_svc,
        "integrations": integrations,
        "voice_personality_store": voice_personality_store,
        "voice_coordinator": voice_coordinator,
        "tool_router": tool_router,
        "conversation": conversation,
        "registry": registry,
        "agent": agent,
    }


def print_history(store: TaskStore, limit: int = 10) -> None:
    tasks = store.get_recent_tasks(limit=limit)
    if not tasks:
        print("No recorded tasks yet.\n")
        return
    print("\nRecent Tasks:")
    for t in tasks:
        print(
            f"  #{t['id']} [{t['status']}] "
            f"steps={t['total_steps']} ({t['duration_ms']}ms) "
            f"— {t['goal']}"
        )
    print()


def run_cli() -> None:
    rt = build_runtime()
    store: TaskStore = rt["store"]
    memory: MemoryManager = rt["memory"]
    kb: KnowledgeBase = rt["kb"]
    registry: ToolRegistry = rt["registry"]
    agent: Orchestrator = rt["agent"]

    print(
        f"Rivo v2.0 ready (model: {rt['model']}, workspace: {rt['workspace'].resolve()}).\n"
        f"Audit DB: {rt['db_path'].resolve()}\n"
        f"Registered tools ({len(registry.list_tools())}): {', '.join(registry.list_tools())}\n"
        "Type 'voice' to speak a command, 'history' for past tasks, 'index' to index docs, or 'exit' to quit.\n"
    )

    try:
        while True:
            try:
                goal = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nRivo: Bye.")
                break

            if not goal:
                continue
            if goal.lower() in {"exit", "quit"}:
                print("Rivo: Bye.")
                break
            if goal.lower() == "clear":
                agent.reset_conversation()
                print("Conversation history cleared.\n")
                continue
            if goal.lower() == "history":
                print_history(store)
                continue
            if goal.lower().startswith("memory"):
                q = goal[6:].strip()
                if q:
                    hits = memory.retrieve_relevant(q, top_k=6)
                    if not hits:
                        print("No matching personal memories.\n")
                    else:
                        print(f"\nRetrieved {len(hits)} memories for '{q}':")
                        for h in hits:
                            print(
                                f"  [{h.record.classification}] ({h.record.category}) "
                                f"{h.record.title} (score={h.score}, via={h.matched_via})"
                            )
                        print()
                else:
                    counts = {k: v for k, v in memory.personal.category_counts().items() if v > 0}
                    total = sum(counts.values())
                    print(f"\nPersonal Memory: {total} active records — {counts}\n")
                continue
            if goal.lower() == "index":
                stats = kb.index_directory(rt["workspace"])
                print(
                    f"Indexed {stats['files_indexed']} files "
                    f"({stats['chunks_indexed']} chunks).\n"
                )
                continue
            if goal.lower() == "voice":
                from app.voice.stt import MacOSSpeechRecognizer
                from app.voice.tts import VoiceSpeaker

                recognizer = MacOSSpeechRecognizer()
                speaker = VoiceSpeaker(enabled=True)
                print("Listening… speak now (stops automatically on pause).")
                transcript = recognizer.listen(
                    on_event=lambda ev: (
                        print(f"\rHeard: {ev.text}", end="", flush=True)
                        if ev.type == "partial"
                        else None
                    ),
                    hands_free=True,
                )
                print()
                if not transcript:
                    print("No speech detected.\n")
                    speaker.close()
                    continue
                print(f"You (voice): {transcript}")
                try:
                    answer = agent.run(transcript)
                    print(f"\nRivo:\n{answer}\n")
                    speaker.speak(answer)
                except Exception as exc:
                    print(f"\n[Error] {exc}\n")
                finally:
                    speaker.close()
                continue

            try:
                answer = agent.run(goal)
                print(f"\nRivo:\n{answer}\n")
            except Exception as exc:
                print(f"\n[Error] {exc}\n")
    finally:
        rt["browser"].close()
        rt["fs_index"].close()
        rt["personal_voice"].close()
        store.close()
        memory.close()
        kb.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Rivo v2.0 — Voice & Local AI Desktop Agent")
    parser.add_argument(
        "--ui",
        action="store_true",
        help="Launch the PySide6 desktop control center and floating voice HUD.",
    )
    parser.add_argument(
        "--hud",
        action="store_true",
        help="Launch directly into the Skydive-style floating voice HUD pill.",
    )
    parser.add_argument(
        "--background",
        action="store_true",
        help="Run silently in the macOS menu bar with always-on 'Hey Rivo' voice wake.",
    )
    args = parser.parse_args()

    if args.ui or args.hud or args.background:
        from app.ui.window import launch_desktop_ui

        launch_desktop_ui(hud_only=args.hud, background=args.background)
    else:
        run_cli()


if __name__ == "__main__":
    main()
