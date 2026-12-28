import os
from pathlib import Path

from dotenv import load_dotenv

from app.agent.orchestrator import Orchestrator
from app.llm.ollama_client import OllamaClient
from app.llm.prompts import ORCHESTRATOR_SYSTEM_PROMPT
from app.security.permissions import PermissionChecker
from app.tools.filesystem import register_filesystem_tools
from app.tools.registry import ToolRegistry


def main() -> None:
    load_dotenv()

    model = os.getenv("OLLAMA_MODEL", "qwen3.5:4b")
    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    timeout = int(os.getenv("OLLAMA_TIMEOUT", "120"))
    workspace = Path(os.getenv("OPERATOR_WORKSPACE", "workspace"))

    client = OllamaClient(model=model, base_url=base_url, timeout=timeout)
    permissions = PermissionChecker()
    registry = ToolRegistry()
    register_filesystem_tools(registry, workspace)

    agent = Orchestrator(
        client=client,
        registry=registry,
        permissions=permissions,
        system_prompt=ORCHESTRATOR_SYSTEM_PROMPT,
    )

    print(
        f"OPERATOR ready (model: {model}, workspace: {workspace.resolve()}).\n"
        f"Registered tools: {', '.join(registry.list_tools())}\n"
        "Type 'exit' to quit.\n"
    )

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

        try:
            answer = agent.run(goal)
            print(f"\nOPERATOR:\n{answer}\n")
        except Exception as exc:
            print(f"\n[Error] {exc}\n")


if __name__ == "__main__":
    main()
