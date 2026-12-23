"""Pluggable LLM backends for structured tire extraction."""
from __future__ import annotations
import json, re
from dataclasses import dataclass
from typing import Any, Protocol
import httpx
from tire_intel.config import Settings
from tire_intel.utils.retry import RetryableError, retry_async
from .heuristic import heuristic_extract
from .prompts import build_messages

_JSON_FENCE = re.compile(r"^\s*`(?:json)?\s*|\s*`\s*$", re.IGNORECASE)

class LLMError(RuntimeError):
    pass

@dataclass(frozen=True)
class LLMResponse:
    payload: dict[str, Any]
    model: str
    raw: str

class ExtractionLLM(Protocol):
    model_name: str
    async def extract(self, text: str, context: dict[str, object] | None = None) -> LLMResponse: ...

class OpenAICompatibleLLM:
    def __init__(self, *, base_url: str, api_key: str, model: str, timeout: float = 30.0, retries: int = 3) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.retries = retries
        self.model_name = model

    async def _once(self, text: str, context: dict[str, object] | None) -> LLMResponse:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body = {"model": self.model, "messages": build_messages(text, context), "temperature": 0, "response_format": {"type": "json_object"}}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
        except httpx.RequestError as exc:
            raise RetryableError(f"LLM transport error: {exc}") from exc
        if response.status_code == 429 or 500 <= response.status_code < 600:
            retry_after = response.headers.get("Retry-After")
            delay = float(retry_after) if retry_after and retry_after.isdigit() else None
            raise RetryableError(f"LLM returned HTTP {response.status_code}", retry_after=delay)
        if response.status_code >= 400:
            raise LLMError(f"LLM returned HTTP {response.status_code}: {response.text[:500]}")
        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
            cleaned = _JSON_FENCE.sub("", str(content).strip()).strip()
            payload = json.loads(cleaned)
            if not isinstance(payload, dict):
                raise ValueError("LLM response is not a JSON object")
        except (KeyError, ValueError, TypeError) as exc:
            raise LLMError(f"Invalid LLM JSON response: {exc}") from exc
        return LLMResponse(payload=payload, model=self.model, raw=str(content))

    async def extract(self, text: str, context: dict[str, object] | None = None) -> LLMResponse:
        return await retry_async(lambda: self._once(text, context), attempts=self.retries, label="llm extraction")

class OllamaLLM(OpenAICompatibleLLM):
    def __init__(self, *, model: str, base_url: str | None = None, **kwargs: Any) -> None:
        super().__init__(base_url=base_url or "http://localhost:11434/v1", api_key=kwargs.pop("api_key", "ollama") or "ollama", model=model, **kwargs)

class HeuristicLLM:
    model_name = "heuristic-v1"
    async def extract(self, text: str, context: dict[str, object] | None = None) -> LLMResponse:
        listing = heuristic_extract(text)
        return LLMResponse(payload=listing.model_dump(mode="json"), model=self.model_name, raw=json.dumps(listing.model_dump(mode="json"), ensure_ascii=False))

class StaticLLM:
    def __init__(self, payload: dict[str, Any], model: str = "test-model") -> None:
        self.payload = payload
        self.model_name = model
    async def extract(self, text: str, context: dict[str, object] | None = None) -> LLMResponse:
        return LLMResponse(payload=dict(self.payload), model=self.model_name, raw=json.dumps(self.payload))

def build_llm(settings: Settings) -> ExtractionLLM:
    provider = settings.llm_provider
    if provider in {"heuristic", "offline", "none"}:
        return HeuristicLLM()
    if provider == "ollama":
        return OllamaLLM(model=settings.llm_model, base_url=settings.llm_base_url if "11434" in settings.llm_base_url else "http://localhost:11434/v1", timeout=settings.llm_timeout, retries=settings.llm_max_retries)
    if provider in {"openai-compatible", "openai", "vllm"}:
        return OpenAICompatibleLLM(base_url=settings.llm_base_url, api_key=settings.llm_api_key, model=settings.llm_model, timeout=settings.llm_timeout, retries=settings.llm_max_retries)
    raise LLMError(f"Unknown TIRE_LLM_PROVIDER: {provider}")
