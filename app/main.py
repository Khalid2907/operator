import os

from dotenv import load_dotenv

from app.llm.ollama_client import OllamaClient

SYSTEM_PROMPT = (
    "You are OPERATOR, a concise, helpful local AI assistant running on macOS. "
    "Answer clearly in the same language the user writes in."
)


def main():
    load_dotenv()

    model = os.getenv("OLLAMA_MODEL", "qwen3.5:4b")
    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    timeout = int(os.getenv("OLLAMA_TIMEOUT", "120"))

    client = OllamaClient(model=model, base_url=base_url, timeout=timeout)
    history: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]

    print(
        f"OPERATOR ready (model: {model}). "
        "Type 'exit' to quit or 'reset' to clear chat history.\n"
    )

    while True:
        try:
            prompt = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nOPERATOR: Bye.")
            break

        if not prompt:
            continue
        if prompt.lower() in {"exit", "quit"}:
            print("OPERATOR: Bye.")
            break
        if prompt.lower() == "reset":
            history = [{"role": "system", "content": SYSTEM_PROMPT}]
            print("OPERATOR: Conversation history cleared.\n")
            continue

        history.append({"role": "user", "content": prompt})

        try:
            reply = client.chat_messages(history)
            answer = reply.get("content", "")
            history.append({"role": "assistant", "content": answer})
            print(f"\nOPERATOR:\n{answer}\n")
        except Exception as exc:
            history.pop()
            print(f"\n[Error] {exc}\n")


if __name__ == "__main__":
    main()
