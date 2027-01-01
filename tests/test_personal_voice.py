import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.agent.orchestrator import Orchestrator
from app.personal_voice.analyzer import build_personal_voice_profile
from app.personal_voice.engine import PersonalVoiceEngine, register_personal_voice_tools
from app.personal_voice.importer import import_chatgpt_export
from app.personal_voice.language import (
    classify_context,
    classify_message_type,
    detect_language_mix,
)
from app.personal_voice.sanitizer import contains_sensitive_payload, scrub_for_training
from app.personal_voice.store import PersonalVoiceStore
from app.personal_voice.trainer import (
    export_sft_dataset,
    generate_personalized_modelfile,
)
from app.security.permissions import PermissionChecker
from app.tools.registry import ToolRegistry
from scripts.privacy_guard import check_path_violation


class _MockVoiceLLM:
    model = "rivo-personal"

    def __init__(self) -> None:
        self.seen_messages: list[list[dict[str, Any]]] = []

    def chat_messages(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.seen_messages.append([dict(m) for m in messages])
        return {"role": "assistant", "content": "Got it — concise plan ready."}


class TestPersonalVoiceEngine(unittest.TestCase):
    def test_sanitizer_blocks_secrets_and_scrubs_pii(self) -> None:
        fake_sk = "sk" + "-" + ("abcdefghij1234567890")
        fake_pw = "pass" + "word" + "=" + "SuperSecret999"
        self.assertTrue(contains_sensitive_payload(f"my api key is {fake_sk}"))
        self.assertTrue(contains_sensitive_payload(fake_pw))
        self.assertTrue(contains_sensitive_payload("4532 1234 5678 9012"))
        self.assertFalse(contains_sensitive_payload("fix the python async bug please"))

        scrubbed = scrub_for_training(
            "Contact test.user@example.org or +1 555-234-5678 at https://example.test/?token=abc123456"
        )
        self.assertNotIn("test.user@example.org", scrubbed)
        self.assertNotIn("555-234-5678", scrubbed)
        self.assertNotIn("abc123456", scrubbed)
        self.assertIn("[EMAIL]", scrubbed)
        self.assertIn("[PHONE]", scrubbed)

    def test_language_context_and_message_type_detection(self) -> None:
        self.assertEqual(detect_language_mix("refactor the python fastapi router"), "en")
        self.assertEqual(detect_language_mix("ازاي اظبط الكود ده بسرعة"), "ar")
        self.assertEqual(detect_language_mix("عايز اظبط ال python api في المشروع"), "mixed")
        self.assertEqual(detect_language_mix("ezay a3mel keda 3ashan mesh fahem"), "arabizi")

        self.assertEqual(classify_context("debug the python sqlite traceback"), "programming")
        self.assertEqual(classify_context("draft client proposal and agency pricing strategy"), "business")
        self.assertEqual(classify_context("logo typography and brand identity layout in figma"), "design")

        self.assertEqual(classify_message_type("no I mean make it shorter"), "correction")
        self.assertEqual(classify_message_type("how does sqlite wal work?"), "question")
        self.assertEqual(classify_message_type("fix the build error"), "command")

    def test_chatgpt_export_import_profile_sft_and_modelfile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            export_dir = root / "export"
            export_dir.mkdir()

            synthetic_convs = [
                {
                    "conversation_id": "conv-1",
                    "title": "Python Refactor",
                    "create_time": 1735000000.0,
                    "is_do_not_remember": False,
                    "current_node": "n3",
                    "mapping": {
                        "n0": {"id": "n0", "parent": None, "message": None},
                        "n1": {
                            "id": "n1",
                            "parent": "n0",
                            "message": {
                                "id": "m1",
                                "author": {"role": "user"},
                                "create_time": 1735000001.0,
                                "content": {"content_type": "text", "parts": ["fix the python api error quickly"]},
                            },
                        },
                        "n2": {
                            "id": "n2",
                            "parent": "n1",
                            "message": {
                                "id": "m2",
                                "author": {"role": "assistant"},
                                "create_time": 1735000002.0,
                                "content": {"content_type": "text", "parts": ["Check the request schema and return a 422 response cleanly."]},
                            },
                        },
                        "n3": {
                            "id": "n3",
                            "parent": "n2",
                            "message": {
                                "id": "m3",
                                "author": {"role": "user"},
                                "create_time": 1735000003.0,
                                "content": {"content_type": "text", "parts": ["my password is SecretPassword123!"]},
                            },
                        },
                    },
                },
                {
                    "conversation_id": "conv-2",
                    "title": "Arabic Casual Chat",
                    "create_time": 1735000100.0,
                    "is_do_not_remember": False,
                    "current_node": "b2",
                    "mapping": {
                        "b1": {
                            "id": "b1",
                            "parent": None,
                            "message": {
                                "id": "mb1",
                                "author": {"role": "user"},
                                "create_time": 1735000101.0,
                                "content": {"content_type": "text", "parts": ["عايز افهم ال docker بيشتغل ازاي ببساطة"]},
                            },
                        },
                        "b2": {
                            "id": "b2",
                            "parent": "b1",
                            "message": {
                                "id": "mb2",
                                "author": {"role": "assistant"},
                                "create_time": 1735000102.0,
                                "content": {"content_type": "text", "parts": ["دوكر بيعزل البرنامج ومعاه كل المكتبات في حاوية خفيفة."]},
                            },
                        },
                    },
                },
                {
                    "conversation_id": "conv-private",
                    "title": "Temporary Private Chat",
                    "create_time": 1735000200.0,
                    "is_do_not_remember": True,
                    "current_node": "p1",
                    "mapping": {
                        "p1": {
                            "id": "p1",
                            "parent": None,
                            "message": {
                                "id": "mp1",
                                "author": {"role": "user"},
                                "content": {"content_type": "text", "parts": ["do not import this temporary chat"]},
                            },
                        }
                    },
                },
            ]
            (export_dir / "conversations-000.json").write_text(
                json.dumps(synthetic_convs, ensure_ascii=False), encoding="utf-8"
            )
            (export_dir / "message_feedback.json").write_text(
                json.dumps([{"id": "m2", "rating": "thumbsUp"}]), encoding="utf-8"
            )

            store = PersonalVoiceStore(root / "pv.db")
            try:
                stats = import_chatgpt_export(export_dir, store)
                self.assertEqual(stats["conversations_imported"], 2)
                self.assertEqual(stats["conversations_skipped_do_not_remember"], 1)
                self.assertEqual(stats["interactions_inserted"], 2)
                self.assertEqual(stats["interactions_skipped_sensitive"], 1)

                # Re-running import is strictly idempotent
                stats_again = import_chatgpt_export(export_dir, store)
                self.assertEqual(stats_again["interactions_inserted"], 0)
                self.assertEqual(stats_again["interactions_duplicate"], 2)

                # Profile analysis produces measured stats
                profile_path = root / "profile.json"
                profile = build_personal_voice_profile(store, profile_path)
                self.assertTrue(profile_path.exists())
                self.assertEqual(profile["corpus_summary"]["active_interactions"], 2)
                self.assertGreater(profile["measured_metrics"]["median_user_words"], 0)

                # SFT JSONL export
                sft = export_sft_dataset(store, root / "sft")
                self.assertEqual(sft["total_curated"], 2)
                self.assertTrue((root / "sft" / "train.jsonl").exists())

                # Modelfile preserves Qwen 3.5 repeat_penalty 1.0
                mf = generate_personalized_modelfile(profile, root / "Modelfile.rivo-personal")
                mf_text = mf.read_text(encoding="utf-8")
                self.assertIn("FROM qwen3.5:4b", mf_text)
                self.assertIn("PARAMETER repeat_penalty 1.0", mf_text)
            finally:
                store.close()

    def test_engine_orchestrator_injection_tools_and_continuous_learning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine = PersonalVoiceEngine(root / "pv.db", root / "profile.json")
            try:
                engine.store.add_interaction(
                    conv_id="seed-1",
                    title="API Design",
                    source="chatgpt_export",
                    user_text="keep the python fastapi endpoints super clean",
                    assistant_text="Use Pydantic models and dependency injection.",
                    language_mix="en",
                    context="programming",
                    message_type="command",
                    word_count=7,
                    is_lowercase=True,
                )
                engine.refresh_profile()

                ctx_block = engine.format_style_context("help me debug this python fastapi endpoint")
                self.assertIn("PERSONAL VOICE ADAPTATION", ctx_block)
                self.assertIn("context=programming", ctx_block)
                self.assertLessEqual(len(ctx_block), 550)

                # Wire into Orchestrator + Tools
                reg = ToolRegistry()
                register_personal_voice_tools(reg, engine)
                perms = PermissionChecker(mode="balanced")
                search_res = reg.execute("search_past_conversations", {"query": "fastapi"}, perms)
                self.assertTrue(search_res["ok"])
                self.assertEqual(len(search_res["result"]), 1)

                prof_res = reg.execute("get_personal_voice_profile", {}, perms)
                self.assertTrue(prof_res["ok"])
                self.assertEqual(prof_res["result"]["corpus_summary"]["active_interactions"], 1)

                llm = _MockVoiceLLM()
                orch = Orchestrator(
                    client=llm,
                    registry=reg,
                    permissions=perms,
                    system_prompt="BASE SYS",
                    personal_voice=engine,
                )
                ans = orch.run("fix my python endpoint quickly")
                self.assertIn("concise", ans)
                # Folded into single messages[0] system prompt!
                sys_msgs = [m for m in llm.seen_messages[0] if m["role"] == "system"]
                self.assertEqual(len(sys_msgs), 1)
                self.assertIn("PERSONAL VOICE ADAPTATION", sys_msgs[0]["content"])
                # Continuous learning stored the new live turn
                self.assertEqual(engine.store.compute_stats()["interactions"], 2)
            finally:
                engine.close()

    def test_privacy_guard_blocks_export_folders_and_training_artifacts(self) -> None:
        blocked_samples = [
            "user-data/conversations-000.json",
            "chatgpt_export/user_settings.json",
            "conversations-012.json",
            "export_manifest.json",
            "personal_voice_profile.json",
            "Modelfile.rivo-personal",
            "sft/train.jsonl",
            "attachments/file-abc123.dat",
        ]
        for sample in blocked_samples:
            self.assertIsNotNone(
                check_path_violation(sample),
                f"Expected privacy_guard to block '{sample}'",
            )


if __name__ == "__main__":
    unittest.main()
