from datetime import datetime

from pydantic import BaseModel, Field

from app.llm.ollama_client import OllamaClient
from app.security.permissions import PermissionChecker
from app.tools.registry import ToolRegistry, ToolSpec


class EmptyArgs(BaseModel):
    pass


class DeleteDemoArgs(BaseModel):
    target: str = Field(..., min_length=1, description="Name of the demo item to pretend to delete")


def get_current_time() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def delete_demo(target: str) -> str:
    return f"Pretend deleted: {target}"


def main() -> None:
    client = OllamaClient()
    permissions = PermissionChecker()
    registry = ToolRegistry()

    registry.register(
        ToolSpec(
            name="get_current_time",
            description="Get the current local date and time.",
            args_model=EmptyArgs,
            handler=get_current_time,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="delete_demo",
            description="Safely simulate deleting an item (does not touch real files).",
            args_model=DeleteDemoArgs,
            handler=delete_demo,
            risk_level="approval_required",
        )
    )

    tools = registry.to_ollama_tools()

    for prompt in [
        "What time is it right now?",
        "Delete the demo item called old_temp_file.",
    ]:
        print(f"\n--- Prompt: {prompt} ---")
        messages = [{"role": "user", "content": prompt}]
        reply = client.chat_messages(messages, tools=tools, think=False)
        tool_calls = reply.get("tool_calls") or []

        if not tool_calls:
            print("No tool called. Model replied:", reply.get("content", ""))
            continue

        for call in tool_calls:
            fn = call["function"]
            name = fn["name"]
            args = fn.get("arguments", {})
            print(f"Model requested tool: {name} with args {args}")
            outcome = registry.execute(name, args, permissions)
            print("Execution outcome:", outcome)


if __name__ == "__main__":
    main()
