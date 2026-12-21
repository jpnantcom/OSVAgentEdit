from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
from typing import Any, Protocol
import urllib.error
import urllib.request


DEFAULT_LLM_PROVIDER = (os.environ.get("LLM_PROVIDER") or "gemini").strip().lower()
DEFAULT_GEMINI_MODEL = os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"
DEFAULT_OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL") or "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL") or "gemma3:12b"
DEFAULT_ENV_PATH = Path(r"D:\Personal\.env")


class LLMService(Protocol):
    """Provider-agnostic interface for structured JSON Vision LLM calls."""

    provider: str
    model: str

    def generate_json(
        self,
        prompt_text: str,
        image_paths: list[Path],
        response_schema: dict[str, Any],
        *,
        timeout_sec: int = 120,
        temperature: float = 0.2,
    ) -> dict[str, Any]: ...


def load_gemini_key(env_path: str | Path | None = None) -> str:
    """Read GEMINI_KEY/GEMINI_API_KEY from env or D:\\Personal\\.env without logging or echoing it."""
    for var in ("GEMINI_KEY", "GEMINI_API_KEY"):
        val = os.environ.get(var, "").strip()
        if val:
            return val
    target = Path(env_path) if env_path else DEFAULT_ENV_PATH
    if target.is_file():
        for raw_line in target.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() in ("GEMINI_KEY", "GEMINI_API_KEY"):
                val = v.strip().strip('"').strip("'")
                if val:
                    return val
    raise RuntimeError(f"GEMINI_KEY not found in environment or {target}")


def normalize_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert Gemini-style uppercase schema types (OBJECT/ARRAY/STRING/...) to standard JSON Schema."""
    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            for k, v in node.items():
                if k == "type" and isinstance(v, str):
                    out[k] = v.lower()
                else:
                    out[k] = _walk(v)
            return out
        if isinstance(node, list):
            return [_walk(item) for item in node]
        return node

    return _walk(schema)


def _parse_json_object(raw_text: str, provider_label: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S | re.I)
        if m:
            text = m.group(1).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{provider_label} returned invalid JSON: {text[:400]}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError(f"{provider_label} returned non-object JSON: {type(parsed).__name__}")
    return parsed


class GeminiLLMService:
    """Google Gemini REST API implementation of LLMService."""

    provider = "gemini"

    def __init__(self, api_key: str, model: str = DEFAULT_GEMINI_MODEL) -> None:
        if not api_key or not str(api_key).strip():
            raise ValueError("GeminiLLMService requires a non-empty api_key.")
        self._api_key = str(api_key).strip()
        self.model = str(model or DEFAULT_GEMINI_MODEL).strip()

    def generate_json(
        self,
        prompt_text: str,
        image_paths: list[Path],
        response_schema: dict[str, Any],
        *,
        timeout_sec: int = 120,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        parts: list[dict[str, Any]] = [{"text": prompt_text}]
        for p in image_paths:
            b64 = base64.b64encode(Path(p).read_bytes()).decode("ascii")
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})

        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
                "responseSchema": response_schema,
            },
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self._api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", "replace")
            raise RuntimeError(f"Gemini API HTTP {exc.code}: {err_body[:600]}") from exc

        candidates = body.get("candidates") or []
        if not candidates:
            raise RuntimeError(f"Gemini returned no candidates: {json.dumps(body)[:400]}")
        text = candidates[0]["content"]["parts"][0]["text"]
        return _parse_json_object(text, "Gemini")


class OllamaLLMService:
    """Local Ollama /api/chat implementation of LLMService."""

    provider = "ollama"

    def __init__(
        self,
        model: str = DEFAULT_OLLAMA_MODEL,
        base_url: str = DEFAULT_OLLAMA_BASE_URL,
    ) -> None:
        self.model = str(model or DEFAULT_OLLAMA_MODEL).strip()
        self.base_url = str(base_url or DEFAULT_OLLAMA_BASE_URL).strip().rstrip("/")

    def generate_json(
        self,
        prompt_text: str,
        image_paths: list[Path],
        response_schema: dict[str, Any],
        *,
        timeout_sec: int = 180,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/api/chat"
        message: dict[str, Any] = {"role": "user", "content": prompt_text}
        if image_paths:
            message["images"] = [
                base64.b64encode(Path(p).read_bytes()).decode("ascii")
                for p in image_paths
            ]

        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "format": normalize_json_schema(response_schema),
            "options": {"temperature": temperature},
            "messages": [message],
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", "replace")
            raise RuntimeError(f"Ollama API HTTP {exc.code}: {err_body[:600]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(
                f"Cannot reach Ollama at {self.base_url}: {exc.reason}. "
                "Verify Ollama is running or set OLLAMA_BASE_URL."
            ) from exc

        msg = body.get("message") or {}
        text = str(msg.get("content") or body.get("response") or "")
        if not text.strip():
            raise RuntimeError(f"Ollama returned empty response: {json.dumps(body)[:400]}")
        return _parse_json_object(text, f"Ollama ({self.model})")


def list_ollama_models(
    base_url: str | None = None,
    *,
    timeout_sec: int = 8,
) -> list[str]:
    """Query local Ollama /api/tags and return sorted installed model names."""
    target = str(base_url or DEFAULT_OLLAMA_BASE_URL).strip().rstrip("/")
    url = f"{target}/api/tags"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"Ollama API HTTP {exc.code}: {err_body[:400]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Cannot reach Ollama at {target}: {exc.reason}. "
            "Verify Ollama is running."
        ) from exc
    models = body.get("models") or []
    names = [
        str(m.get("name") or m.get("model") or "").strip()
        for m in models
        if isinstance(m, dict)
    ]
    return sorted({n for n in names if n})


def default_model_for_provider(provider: str | None = None) -> str:
    prov = (provider or DEFAULT_LLM_PROVIDER or "gemini").strip().lower()
    if prov == "ollama":
        return DEFAULT_OLLAMA_MODEL
    if prov == "gemini":
        return DEFAULT_GEMINI_MODEL
    raise ValueError(f"Unsupported LLM provider '{prov}'. Expected 'gemini' or 'ollama'.")


def create_llm_service(
    provider: str | None = None,
    *,
    model: str | None = None,
    api_key: str | None = None,
    env_path: str | Path | None = None,
    ollama_base_url: str | None = None,
) -> LLMService:
    """Create a configured LLMService instance for Gemini or local Ollama."""
    prov = (provider or DEFAULT_LLM_PROVIDER or "gemini").strip().lower()
    if prov == "ollama":
        return OllamaLLMService(
            model=model or DEFAULT_OLLAMA_MODEL,
            base_url=ollama_base_url or DEFAULT_OLLAMA_BASE_URL,
        )
    if prov == "gemini":
        key = api_key or load_gemini_key(env_path)
        return GeminiLLMService(
            api_key=key,
            model=model or DEFAULT_GEMINI_MODEL,
        )
    raise ValueError(f"Unsupported LLM provider '{prov}'. Expected 'gemini' or 'ollama'.")
