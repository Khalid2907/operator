import tempfile
import unittest
from pathlib import Path

from app.agent.memory import MemoryManager, register_memory_tools
from app.rag.embeddings import LocalHashEmbedder, OllamaEmbedder, cosine_similarity
from app.rag.retrieval import KnowledgeBase, chunk_text, register_rag_tools
from app.security.permissions import PermissionChecker
from app.tools.registry import ToolRegistry


class BrokenOllamaClient:
    def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        raise ConnectionError("Ollama offline")


class TestMemoryAndRAG(unittest.TestCase):
    def test_memory_crud_and_tools(self) -> None:
        memory = MemoryManager(":memory:")
        registry = ToolRegistry()
        register_memory_tools(registry, memory)
        perms = PermissionChecker()

        save_res = registry.execute(
            "save_memory",
            {"key": "preferred_model", "value": "qwen3.5:4b", "category": "preference"},
            perms,
        )
        self.assertTrue(save_res["ok"])

        recall_res = registry.execute("recall_memory", {"query": "qwen3.5"}, perms)
        self.assertTrue(recall_res["ok"])
        self.assertEqual(len(recall_res["result"]), 1)
        self.assertEqual(recall_res["result"][0]["key"], "preferred_model")

        ctx = memory.format_context()
        self.assertEqual(ctx, "")  # Quick notes lack provenance and are excluded from prompt injection.

        self.assertTrue(memory.delete("preferred_model"))
        self.assertEqual(memory.list_all(), [])
        memory.close()

    def test_chunk_text_and_cosine_similarity(self) -> None:
        chunks = chunk_text("A" * 1000, chunk_size=400, overlap=100)
        self.assertEqual(len(chunks), 3)
        self.assertAlmostEqual(cosine_similarity([1.0, 0.0], [1.0, 0.0]), 1.0)
        self.assertAlmostEqual(cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0)

    def test_ollama_embedder_falls_back_gracefully(self) -> None:
        embedder = OllamaEmbedder(client=BrokenOllamaClient())  # type: ignore[arg-type]
        vecs = embedder.embed(["local AI agent", "macOS automation"])
        self.assertEqual(len(vecs), 2)
        self.assertEqual(len(vecs[0]), 256)

    def test_knowledge_base_indexing_and_retrieval_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "architecture.md").write_text(
                "Rivo uses SQLite for audit logging and PySide6 for the desktop UI.",
                encoding="utf-8",
            )
            (root / "recipes.txt").write_text(
                "Pasta carbonara requires eggs, pecorino cheese, and black pepper.",
                encoding="utf-8",
            )

            kb = KnowledgeBase(":memory:", embedder=LocalHashEmbedder())
            registry = ToolRegistry()
            register_rag_tools(registry, kb, root)
            perms = PermissionChecker()

            idx_res = registry.execute("index_workspace_documents", {}, perms)
            self.assertTrue(idx_res["ok"])
            self.assertEqual(idx_res["result"]["files_indexed"], 2)

            search_res = registry.execute(
                "search_knowledge_base",
                {"query": "Which database does Rivo use for audit logging?", "top_k": 2},
                perms,
            )
            self.assertTrue(search_res["ok"])
            matches = search_res["result"]["matches"]
            self.assertGreaterEqual(len(matches), 1)
            self.assertEqual(matches[0]["source_path"], "architecture.md")
            kb.close()


if __name__ == "__main__":
    unittest.main()
