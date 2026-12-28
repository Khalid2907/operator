import os
from pathlib import Path

from dotenv import load_dotenv

from app.agent.orchestrator import Orchestrator
from app.agent.planner import Planner
from app.llm.ollama_client import OllamaClient
from app.llm.prompts import ORCHESTRATOR_SYSTEM_PROMPT
from app.security.permissions import PermissionChecker
from app.storage.database import TaskStore
from app.tools.browser import register_browser_tools
from app.tools.filesystem import register_filesystem_tools
from app.tools.registry import ToolRegistry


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


def main() -> None:
    load_dotenv()

    model = os.getenv("OLLAMA_MODEL", "qwen3.5:4b")
    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    timeout = int(os.getenv("OLLAMA_TIMEOUT", "120"))
    workspace = Path(os.getenv("OPERATOR_WORKSPACE", "workspace"))
    db_path = Path(os.getenv("OPERATOR_DB_PATH", "data/operator.db"))

    client = OllamaClient(model=model, base_url=base_url, timeout=timeout)
    planner = Planner(client=client)
    permissions = PermissionChecker()
    store = TaskStore(db_path=db_path)
    registry = ToolRegistry()
    register_filesystem_tools(registry, workspace)
    register_browser_tools(registry)

    agent = Orchestrator(
        client=client,
        registry=registry,
        permissions=permissions,
        system_prompt=ORCHESTRATOR_SYSTEM_PROMPT,
        planner=planner,
        store=store,
    )

    print(
        f"OPERATOR ready (model: {model}, workspace: {workspace.resolve()}).\n"
        f"Audit DB: {db_path.resolve()}\n"
        f"Registered tools: {', '.join(registry.list_tools())}\n"
        "Type 'history' to see past tasks or 'exit' to quit.\n"
    )

    try:
        while True:
            try:
                goal = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nOPERATOR: Bye.")
                break

            if not goal:
                continue
            if goal.lower() in {"exit", "quit"}:
                print("OPERATOR: Bye.")
                break
            if goal.lower() == "history":
                print_history(store)
                continue

            try:
                answer = agent.run(goal)
                print(f"\nOPERATOR:\n{answer}\n")
            except Exception as exc:
                print(f"\n[Error] {exc}\n")
    finally:
        store.close()


if __name__ == "__main__":
    main()
