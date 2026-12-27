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

    print(f"OPERATOR ready (model: {model}). Type 'reset' to clear history or 'exit' to quit.\n")

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            break

        if not user_input:
            continue
        if user_input.lower() in {"exit", "quit"}:
            break
        if user_input.lower() == "reset":
            history = [{"role": "system", "content": SYSTEM_PROMPT}]
            print("Conversation history cleared.\n")
            continue

        history.append({"role": "user", "content": user_input})

        try:
            reply_message = client.chat_messages(history)
            assistant_text = reply_message.get("content", "")
            history.append({"role": "assistant", "content": assistant_text})
            print(f"\nOPERATOR: {assistant_text}\n")
        except Exception as exc:
            # Remove the failed user message so history stays consistent
            history.pop()
            print(f"\n[Error] {exc}\n")


if __name__ == "__main__":
    main()
