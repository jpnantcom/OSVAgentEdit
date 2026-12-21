from __future__ import annotations

import base64
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import urllib.error

from PIL import Image

import llm_service


class _FakeHTTPResponse:
    def __init__(self, payload: dict) -> None:
        self._bytes = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class LLMServiceTests(unittest.TestCase):
    def test_normalize_json_schema_lowercases_types_without_mutating(self) -> None:
        schema = {
            "type": "OBJECT",
            "properties": {
                "score": {"type": "INTEGER"},
                "items": {"type": "ARRAY", "items": {"type": "STRING"}},
            },
            "required": ["score", "items"],
        }
        norm = llm_service.normalize_json_schema(schema)
        self.assertEqual(norm["type"], "object")
        self.assertEqual(norm["properties"]["score"]["type"], "integer")
        self.assertEqual(norm["properties"]["items"]["type"], "array")
        self.assertEqual(norm["properties"]["items"]["items"]["type"], "string")
        self.assertEqual(schema["type"], "OBJECT")

    def test_create_llm_service_ollama_does_not_require_gemini_key(self) -> None:
        with patch.object(llm_service, "load_gemini_key", side_effect=AssertionError("should not load key")):
            svc = llm_service.create_llm_service(
                "ollama",
                model="qwen2.5vl:7b",
                ollama_base_url="http://localhost:11434/",
            )
        self.assertIsInstance(svc, llm_service.OllamaLLMService)
        self.assertEqual(svc.provider, "ollama")
        self.assertEqual(svc.model, "qwen2.5vl:7b")
        self.assertEqual(svc.base_url, "http://localhost:11434")

    def test_create_llm_service_rejects_unknown_provider(self) -> None:
        with self.assertRaises(ValueError):
            llm_service.create_llm_service("unknown_backend")

    def test_gemini_service_sends_schema_and_parses_json(self) -> None:
        captured: dict = {}

        def fake_urlopen(req, timeout=0):
            captured["url"] = req.full_url
            captured["api_key"] = req.headers.get("X-goog-api-key")
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHTTPResponse(
                {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}
            )

        with TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "test.jpg"
            Image.new("RGB", (8, 8), (255, 0, 0)).save(img_path, format="JPEG")
            svc = llm_service.GeminiLLMService(api_key="secret-test", model="gemini-3.5-flash-lite")
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                out = svc.generate_json("hello", [img_path], {"type": "OBJECT", "properties": {"ok": {"type": "BOOLEAN"}}})

        self.assertEqual(out, {"ok": True})
        self.assertIn("gemini-3.5-flash-lite:generateContent", captured["url"])
        self.assertEqual(captured["api_key"], "secret-test")
        parts = captured["body"]["contents"][0]["parts"]
        self.assertEqual(parts[0]["text"], "hello")
        self.assertIn("inline_data", parts[1])

    def test_ollama_service_sends_images_lowercase_schema_and_handles_fenced_json(self) -> None:
        captured: dict = {}

        def fake_urlopen(req, timeout=0):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHTTPResponse(
                {"message": {"role": "assistant", "content": "```json\n{\"ok\": true}\n```"}}
            )

        with TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "test.jpg"
            buf = BytesIO()
            Image.new("RGB", (8, 8), (0, 255, 0)).save(buf, format="JPEG")
            raw_bytes = buf.getvalue()
            img_path.write_bytes(raw_bytes)
            svc = llm_service.OllamaLLMService(model="gemma3:12b", base_url="http://localhost:11434")
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                out = svc.generate_json(
                    "inspect",
                    [img_path],
                    {"type": "OBJECT", "properties": {"ok": {"type": "BOOLEAN"}}},
                )

        self.assertEqual(out, {"ok": True})
        self.assertEqual(captured["url"], "http://localhost:11434/api/chat")
        self.assertEqual(captured["body"]["model"], "gemma3:12b")
        self.assertFalse(captured["body"]["stream"])
        self.assertEqual(captured["body"]["format"]["type"], "object")
        self.assertEqual(captured["body"]["messages"][0]["images"], [base64.b64encode(raw_bytes).decode("ascii")])

    def test_ollama_unreachable_raises_clear_error(self) -> None:
        svc = llm_service.OllamaLLMService(model="gemma3:12b", base_url="http://localhost:11434")
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("Connection refused")):
            with self.assertRaisesRegex(RuntimeError, "Cannot reach Ollama"):
                svc.generate_json("hi", [], {"type": "OBJECT"})

    def test_list_ollama_models_returns_sorted_unique_names(self) -> None:
        def fake_urlopen(req, timeout=0):
            self.assertEqual(req.full_url, "http://localhost:11434/api/tags")
            return _FakeHTTPResponse(
                {
                    "models": [
                        {"name": "qwen3-vl:8b"},
                        {"name": "gemma3:12b"},
                        {"model": "qwen3-vl:8b"},
                    ]
                }
            )

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            names = llm_service.list_ollama_models("http://localhost:11434/")
        self.assertEqual(names, ["gemma3:12b", "qwen3-vl:8b"])

    def test_project_llm_settings_round_trip(self) -> None:
        from project_store import ProjectDocument, load_project, read_project_summary, save_project, update_project_llm_settings

        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "llm_cfg.duckdb"
            proj = ProjectDocument(
                name="LLMCfg",
                llm_provider="gemini",
                llm_gemini_key="test-key-123",
                llm_ollama_model="",
                llm_ollama_url="http://localhost:11434",
            )
            save_project(proj, db_path)
            loaded = load_project(db_path)
            self.assertEqual(loaded.llm_provider, "gemini")
            self.assertEqual(loaded.llm_gemini_key, "test-key-123")

            update_project_llm_settings(
                db_path,
                provider="ollama",
                gemini_key="test-key-123",
                ollama_model="qwen3-vl:8b",
                ollama_url="http://localhost:11434",
            )
            summary = read_project_summary(db_path)
            self.assertIsNotNone(summary)
            self.assertEqual(summary["llm_provider"], "ollama")
            self.assertEqual(summary["llm_ollama_model"], "qwen3-vl:8b")


if __name__ == "__main__":
    unittest.main()
