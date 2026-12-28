from pathlib import Path

from app.llm.ollama_client import OllamaClient
from app.security.permissions import PermissionChecker
from app.tools.filesystem import register_filesystem_tools
from app.tools.registry import ToolRegistry


def seed_workspace(workspace: Path) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    samples = {
        "notes.txt": "OPERATOR workspace test notes.\n",
        "invoice.pdf": "fake pdf placeholder for testing move_file\n",
        "photo.png": "fake image placeholder\n",
    }
    for name, content in samples.items():
        path = workspace / name
        if not path.exists():
            path.write_text(content, encoding="utf-8")


def main() -> None:
    workspace = Path("workspace")
    seed_workspace(workspace)

    permissions = PermissionChecker()
    registry = ToolRegistry()
    register_filesystem_tools(registry, workspace)

    print("=== 1. Direct Security Check: Path Traversal ===")
    blocked_result = registry.execute("read_file", {"path": "../../.zshrc"}, permissions)
    print("Result:", blocked_result)

    print("\n=== 2. Direct Read Check: list_directory ===")
    list_result = registry.execute("list_directory", {"path": "."}, permissions)
    print("Result:", list_result)

    print("\n=== 3. LLM Tool-Calling Checks (qwen3.5:4b) ===")
    client = OllamaClient()
    tools = registry.to_ollama_tools()

    for prompt in [
        "List the files in my workspace.",
        "Move invoice.pdf into pdfs/invoice.pdf.",
    ]:
        print(f"\n--- Prompt: {prompt} ---")
        reply = client.chat_messages(
            [{"role": "user", "content": prompt}],
            tools=tools,
            think=False,
        )
        tool_calls = reply.get("tool_calls") or []
        if not tool_calls:
            print("No tool called. Model replied:", reply.get("content", ""))
            continue

        for call in tool_calls:
            fn = call["function"]
            name = fn["name"]
            args = fn.get("arguments", {})
            print(f"Model requested: {name}({args})")
            print("Outcome:", registry.execute(name, args, permissions))


if __name__ == "__main__":
    main()
