import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.agent.memory import MemoryManager, register_memory_tools
from app.agent.orchestrator import Orchestrator
from app.memory.models import MemoryRecord, MemoryRelation
from app.memory.store import PersonalMemoryStore
from app.security.permissions import PermissionChecker
from app.storage.database import TaskStore
from app.tools.registry import ToolRegistry

TS = "2026-12-29T12:00:00+00:00"


def _make_sample_records() -> list[MemoryRecord]:
    return [
        MemoryRecord(
            memory_id="id_user",
            memory_scope="personal",
            category="identity",
            classification="FACT",
            title="Core user identity",
            content="Preferred name: Alex. Based in Alexandria.",
            created_at=TS,
            last_confirmed_at=TS,
            confidence=0.95,
            status="active",
            tags=["alex", "identity"],
        ),
        MemoryRecord(
            memory_id="proj_agency",
            memory_scope="project",
            category="projects",
            classification="PROJECT",
            title="Northstar branding agency",
            content="Branding and marketing agency for small businesses.",
            created_at=TS,
            last_confirmed_at=TS,
            confidence=0.9,
            status="active",
            project_name="agency",
            tags=["agency", "branding", "marketing", "clients", "وكالة", "عملاء"],
            relations=[MemoryRelation(relation_type="led_by", target_id="biz_roles")],
        ),
        MemoryRecord(
            memory_id="biz_roles",
            memory_scope="project",
            category="business",
            classification="FACT",
            title="Agency leadership roles",
            content="Alex acts as CEO; Sam manages sales and operations as COO.",
            created_at=TS,
            last_confirmed_at=TS,
            confidence=0.9,
            status="active",
            project_name="agency",
            tags=["agency", "ceo", "coo", "sales", "وكالة"],
        ),
        MemoryRecord(
            memory_id="skill_python",
            memory_scope="personal",
            category="skills",
            classification="FACT",
            title="Python & backend skills",
            content="Intermediate Python, FastAPI, SQLite, and debugging workflows.",
            created_at=TS,
            confidence=0.85,
            status="active",
            tags=["python", "debug", "backend", "coding", "بايثون"],
            relations=[MemoryRelation(relation_type="runs_on", target_id="env_laptop")],
        ),
        MemoryRecord(
            memory_id="env_laptop",
            memory_scope="project",
            category="technical_environment",
            classification="FACT",
            title="Development laptop hardware",
            content="16GB RAM ARM laptop running macOS and local Ollama models.",
            created_at=TS,
            confidence=0.95,
            status="active",
            tags=["laptop", "16gb", "ram", "ollama", "macos"],
        ),
        MemoryRecord(
            memory_id="pref_wardrobe",
            memory_scope="personal",
            category="preferences",
            classification="PREFERENCE",
            title="Wardrobe style preference",
            content="Prefers minimalist hoodies and relaxed denim jeans.",
            created_at=TS,
            confidence=0.75,
            status="needs_confirmation",
            expiration_or_review_date="2027-06-30",
            tags=["fashion", "hoodies", "jeans", "wardrobe"],
        ),
        MemoryRecord(
            memory_id="fin_budget",
            memory_scope="personal",
            category="financial_context",
            classification="HISTORICAL",
            title="Historical wardrobe budget",
            content="Previous winter wardrobe budget estimate was 5,000 units.",
            created_at=TS,
            confidence=0.7,
            status="needs_confirmation",
            sensitivity="private",
            expiration_or_review_date="2027-03-31",
            tags=["budget", "wardrobe", "historical"],
        ),
        MemoryRecord(
            memory_id="proj_mystery_cipher",
            memory_scope="project",
            category="projects",
            classification="UNKNOWN",
            title="Quantum Cipher Box (details unknown)",
            content="Mentioned previously; implementation details and status are unknown.",
            created_at=TS,
            confidence=0.3,
            status="needs_confirmation",
            project_name="quantum_cipher_box",
            tags=["quantum cipher box", "cipher", "unknown"],
        ),
        MemoryRecord(
            memory_id="restricted_note",
            memory_scope="personal",
            category="restricted_sensitive",
            classification="FACT",
            title="Private medical reminder",
            content="Restricted health note that must remain isolated by default.",
            created_at=TS,
            confidence=0.9,
            status="active",
            sensitivity="restricted",
            tags=["medical", "health", "private"],
        ),
    ]


class _CapturingFakeLLM:
    def __init__(self) -> None:
        self.model = "fake-model"
        self.seen_messages: list[list[dict[str, Any]]] = []

    def chat_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        think: bool | None = None,
        format: str | dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self.seen_messages.append(messages)
        return {"role": "assistant", "content": "Acknowledged."}


class TestPersonalMemorySystem(unittest.TestCase):
    def test_crud_history_and_directory_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mem_dir = tmp_path / "personal_memory"
            store = PersonalMemoryStore(tmp_path / "rivo.db", memory_dir=mem_dir)
            try:
                counts = store.bulk_import(_make_sample_records())
                self.assertEqual(counts["created"], 9)

                # Update preserves previous version in history
                rec = store.get("id_user")
                assert rec is not None
                updated = rec.model_copy(update={"content": "Preferred name: Alex. Based in Cairo."})
                res = store.upsert(updated, change_reason="relocated")
                self.assertEqual(res["action"], "updated")
                hist = store.get_history("id_user")
                self.assertEqual(len(hist), 1)
                self.assertIn("Alexandria", hist[0]["previous_json"])

                # Directory structure & manifest exist
                manifest_path = mem_dir / "memory_manifest.json"
                self.assertTrue(manifest_path.exists())
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                self.assertEqual(manifest["storage_mode"], "local_only")
                self.assertTrue((mem_dir / "projects" / "agency.json").exists())
                self.assertTrue((mem_dir / "projects" / "quantum_cipher_box.json").exists())
                self.assertTrue((mem_dir / "interactions" / "interaction_history.db").exists())
                self.assertTrue((mem_dir / "retrieval" / "vector_index" / "embeddings.json").exists())

                # Delete also archives prior version
                self.assertTrue(store.delete("id_user"))
                self.assertIsNone(store.get("id_user"))
                self.assertEqual(len(store.get_history("id_user")), 2)
            finally:
                store.close()

    def test_inference_promotion_guard_and_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mem_dir = tmp_path / "personal_memory"
            store = PersonalMemoryStore(tmp_path / "rivo.db", memory_dir=mem_dir)
            try:
                inf = MemoryRecord(
                    memory_id="inf_prefers_dark",
                    memory_scope="personal",
                    category="preferences",
                    classification="INFERENCE",
                    title="Likely prefers dark UI",
                    content="Observed using dark mode across editors.",
                    created_at=TS,
                    confidence=0.6,
                )
                store.upsert(inf)

                # Silent promotion to FACT must raise ValueError
                with self.assertRaises(ValueError):
                    store.upsert(inf.model_copy(update={"classification": "FACT"}))

                # Explicit user confirmation promotes cleanly and logs feedback
                confirmed = store.confirm_memory("inf_prefers_dark", promote_to_fact=True)
                self.assertEqual(confirmed.classification, "FACT")
                self.assertEqual(confirmed.status, "active")
                self.assertIsNotNone(confirmed.last_confirmed_at)
                corrections = json.loads(
                    (mem_dir / "feedback" / "corrections.json").read_text(encoding="utf-8")
                )
                self.assertEqual(len(corrections), 1)
                self.assertEqual(corrections[0]["type"], "confirmed")
            finally:
                store.close()

    def test_supersede_preserves_old_record_and_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = PersonalMemoryStore(tmp_path / "rivo.db", memory_dir=None)
            try:
                old = MemoryRecord(
                    memory_id="edu_hs",
                    memory_scope="personal",
                    category="education",
                    classification="HISTORICAL",
                    title="High school student",
                    content="Attending high school.",
                    created_at=TS,
                )
                store.upsert(old)
                new = MemoryRecord(
                    memory_id="edu_uni",
                    memory_scope="personal",
                    category="education",
                    classification="FACT",
                    title="University student",
                    content="Studying CS at university.",
                    created_at=TS,
                )
                store.supersede_memory("edu_hs", new, reason="graduated")

                old_after = store.get("edu_hs")
                new_after = store.get("edu_uni")
                assert old_after is not None and new_after is not None
                self.assertEqual(old_after.status, "superseded")
                self.assertEqual(old_after.relations[0].target_id, "edu_uni")
                self.assertEqual(new_after.status, "active")
                self.assertEqual(new_after.relations[0].target_id, "edu_hs")
                # Default active listing excludes superseded record
                active_ids = [r.memory_id for r in store.list_records()]
                self.assertNotIn("edu_hs", active_ids)
                self.assertIn("edu_uni", active_ids)
            finally:
                store.close()

    def test_credential_blocking_and_optout_topics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mm = MemoryManager(tmp_path / "rivo.db", memory_dir=None)
            try:
                with self.assertRaises(PermissionError):
                    mm.save("openai_key", "sk-1234567890abcdefghijklmnop")
                with self.assertRaises(PermissionError):
                    mm.personal.upsert(
                        MemoryRecord(
                            memory_id="bad_secret",
                            memory_scope="personal",
                            category="identity",
                            classification="FACT",
                            title="My login",
                            content="password: supersecretvalue123",
                            created_at=TS,
                        )
                    )

                mm.personal.add_optout_topic("politics")
                with self.assertRaises(PermissionError):
                    mm.personal.upsert(
                        MemoryRecord(
                            memory_id="optout_item",
                            memory_scope="personal",
                            category="preferences",
                            classification="PREFERENCE",
                            title="Politics discussion",
                            content="Views on politics.",
                            created_at=TS,
                        )
                    )
            finally:
                mm.close()

    def test_restricted_category_isolated_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mm = MemoryManager(tmp_path / "rivo.db", memory_dir=None)
            try:
                mm.personal.bulk_import(_make_sample_records())
                default_ids = [r.memory_id for r in mm.personal.list_records()]
                self.assertNotIn("restricted_note", default_ids)

                hits = mm.retrieve_relevant("private medical health reminder", top_k=5)
                self.assertNotIn("restricted_note", [h.record.memory_id for h in hits])

                exported = json.loads(mm.personal.export_json_bundle(include_restricted=False))
                self.assertNotIn("restricted_note", [r["memory_id"] for r in exported["records"]])

                opted_in = mm.personal.list_records(include_restricted=True)
                self.assertIn("restricted_note", [r.memory_id for r in opted_in])
            finally:
                mm.close()

    def test_contextual_retrieval_domain_isolation_and_arabic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mm = MemoryManager(tmp_path / "rivo.db", memory_dir=None)
            try:
                mm.personal.bulk_import(_make_sample_records())

                # Agency query pulls agency + business roles, NOT wardrobe or laptop
                agency_hits = mm.retrieve_relevant("Let's continue working on the agency", top_k=5)
                agency_ids = [h.record.memory_id for h in agency_hits]
                self.assertIn("proj_agency", agency_ids)
                self.assertIn("biz_roles", agency_ids)
                self.assertNotIn("pref_wardrobe", agency_ids)
                self.assertNotIn("env_laptop", agency_ids)

                # Coding query pulls python skill + laptop via relation, NOT wardrobe or agency
                code_hits = mm.retrieve_relevant("Help me debug my Python code", top_k=5)
                code_ids = [h.record.memory_id for h in code_hits]
                self.assertIn("skill_python", code_ids)
                self.assertIn("env_laptop", code_ids)
                self.assertNotIn("pref_wardrobe", code_ids)
                self.assertNotIn("fin_budget", code_ids)

                # UNKNOWN project query surfaces UNKNOWN badge cleanly
                unknown_ctx = mm.retriever.format_prompt_context(
                    "Tell me about Quantum Cipher Box", log_retrieval=False
                )
                self.assertIn("[UNKNOWN|NEEDS_CONFIRMATION]", unknown_ctx)
                self.assertIn("Quantum Cipher Box", unknown_ctx)

                # Arabic query retrieves Arabic-tagged agency records
                ar_hits = mm.retrieve_relevant("عايز نكمل شغل على الوكالة والعملاء", top_k=4)
                ar_ids = [h.record.memory_id for h in ar_hits]
                self.assertIn("proj_agency", ar_ids)
            finally:
                mm.close()

    def test_orchestrator_uses_query_scoped_memory_and_structured_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "rivo.db"
            mm = MemoryManager(db_path, memory_dir=None)
            store = TaskStore(db_path)
            try:
                mm.personal.bulk_import(_make_sample_records())
                registry = ToolRegistry()
                register_memory_tools(registry, mm)
                self.assertIn("save_structured_memory", registry.list_tools())

                perms = PermissionChecker(mode="auto")
                # Verify save_structured_memory tool works through ToolRegistry
                res = registry.execute(
                    "save_structured_memory",
                    {
                        "memory_id": "goal_ship_v1",
                        "category": "goals",
                        "classification": "GOAL",
                        "title": "Ship version 1",
                        "content": "Complete test suite and ship first release.",
                        "tags": ["release", "v1"],
                    },
                    perms,
                )
                self.assertTrue(res["ok"])
                self.assertEqual(res["result"]["action"], "created")

                llm = _CapturingFakeLLM()
                orch = Orchestrator(
                    client=llm,
                    registry=registry,
                    permissions=perms,
                    system_prompt="You are Rivo.",
                    store=store,
                    memory=mm,
                )
                orch.run("Let's continue working on the agency")

                system_text = "\n".join(
                    m["content"] for m in llm.seen_messages[0] if m["role"] == "system"
                )
                self.assertIn("Northstar branding agency", system_text)
                self.assertNotIn("minimalist hoodies", system_text)
            finally:
                mm.close()
                store.close()


if __name__ == "__main__":
    unittest.main()
