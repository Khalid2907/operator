"""Unified CLI and Desktop UI entry point for Rivo."""

from __future__ import annotations

import argparse

from app.agent.memory import MemoryManager
from app.agent.orchestrator import Orchestrator
from app.rag.retrieval import KnowledgeBase
from app.runtime import build_runtime, close_runtime
from app.storage.database import TaskStore
from app.tools.registry import ToolRegistry

__all__ = ["build_runtime", "close_runtime", "main", "print_history", "run_cli"]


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
        f"Rivo v2.1 ready (model: {rt['model']}, workspace: {rt['workspace'].resolve()}).\n"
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
        close_runtime(rt)


def main() -> None:
    parser = argparse.ArgumentParser(description="Rivo v2.1 — Voice & Local AI Desktop Agent")
    parser.add_argument(
        "--ui",
        action="store_true",
        help="Launch the PySide6 desktop control center and floating voice HUD.",
    )
    parser.add_argument(
        "--hud",
        action="store_true",
        help="Launch directly into the floating voice HUD pill.",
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
