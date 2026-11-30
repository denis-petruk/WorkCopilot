"""Ollama structured-output LLM adapter implementing application.ports.LLMClient."""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, TypeVar

from dotenv import load_dotenv
from langchain_ollama import ChatOllama
from pydantic import BaseModel, ValidationError

from application.ports import UsageSnapshot

T = TypeVar("T", bound=BaseModel)

DEFAULT_NUM_CTX = 8192
SCHEMA_NUM_PREDICT_LIMITS: dict[str, int] = {
    "CandidateInterestInference": 256,
    "TailoringDelta": 2048,
}


def _strict_json_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """Build a compact strict JSON Schema where every object requires all extraction properties.

    - Forces Ollama's grammar to emit every field instead of skipping defaulted lists/objects.
    - Omits runtime-only Skill field (`status`) so the model emits compact
      `{"name": "..."}` objects and Pydantic fills defaults on validation.
    """
    raw = schema.model_json_schema()

    skill_def = raw.get("$defs", {}).get("Skill")
    if isinstance(skill_def, dict) and isinstance(skill_def.get("properties"), dict):
        skill_def["properties"].pop("status", None)

    def _enforce(node: Any) -> None:
        if isinstance(node, dict):
            if "properties" in node and isinstance(node["properties"], dict):
                node["required"] = list(node["properties"].keys())
                node["additionalProperties"] = False
            for value in node.values():
                _enforce(value)
        elif isinstance(node, list):
            for item in node:
                _enforce(item)

    _enforce(raw)
    return raw


class OllamaLLMClient:
    """Local ChatOllama client with strict JSON Schema output, M5 24 GB defaults, and runnable caching."""

    def __init__(
        self,
        env_path: Path | None = None,
        *,
        base_url: str | None = None,
        timeout: float | None = None,
    ) -> None:
        load_dotenv(env_path or (Path(__file__).resolve().parents[2] / ".env"))
        raw_url = base_url or os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
        self._base_url = raw_url.strip().rstrip("/") or "http://127.0.0.1:11434"
        self._usage = UsageSnapshot()
        self._timeout = float(timeout) if timeout is not None else float(os.getenv("OLLAMA_TIMEOUT", "120"))
        self._runnables: dict[tuple[str, type[BaseModel], int, float], Any] = {}
        self._call_lock = asyncio.Lock()

    def effective_num_ctx(self) -> int:
        """Return bounded context window (`<= 8192`) for M5 24 GB unified memory."""
        raw_ctx = int(os.getenv("OLLAMA_NUM_CTX", str(DEFAULT_NUM_CTX)))
        return min(max(raw_ctx, 1), DEFAULT_NUM_CTX)

    @staticmethod
    def effective_num_predict(schema: type[BaseModel], num_predict: int | None) -> int:
        """Return token budget capped by schema-specific Phase 3 ceilings."""
        requested = num_predict if num_predict is not None else int(os.getenv("OLLAMA_NUM_PREDICT", "8192"))
        bounded = max(1, requested)
        ceiling = SCHEMA_NUM_PREDICT_LIMITS.get(schema.__name__)
        return min(bounded, ceiling) if ceiling is not None else bounded

    def model_name(self, model_env: str = "MODEL_EXTRACT") -> str:
        name = os.getenv(model_env, "").strip()
        if not name:
            raise ValueError(f"Set {model_env} in .env")
        return name

    def temperature_for(self, model_env: str = "MODEL_EXTRACT") -> float:
        """Use 0.3 editorial temperature for MODEL_WRITER and 0.0 deterministic decoding elsewhere."""
        if model_env == "MODEL_WRITER":
            return float(os.getenv("WRITER_TEMPERATURE", "0.3"))
        return float(os.getenv("OLLAMA_TEMPERATURE", "0"))

    def usage_snapshot(self) -> UsageSnapshot:
        """Return run-local token usage from provider metadata."""
        return self._usage

    def reset_usage(self) -> None:
        """Zero the run-local counters; nothing is ever persisted."""
        self._usage = UsageSnapshot()

    def check_health(self, required_models: tuple[str, ...] = ()) -> tuple[bool, str]:
        """Verify local Ollama `/api/tags` reachability and presence of all required model tags."""
        url = f"{self._base_url}/api/tags"
        req_timeout = min(self._timeout, 5.0)
        try:
            with urllib.request.urlopen(url, timeout=req_timeout) as resp:
                if getattr(resp, "status", 200) >= 400:
                    return False, f"Ollama /api/tags returned HTTP {resp.status}"
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            return False, f"Ollama unreachable at {self._base_url}: {exc}"

        models_raw = payload.get("models") if isinstance(payload, dict) else None
        available: set[str] = set()
        if isinstance(models_raw, list):
            for entry in models_raw:
                if isinstance(entry, dict):
                    tag = str(entry.get("name") or entry.get("model") or "").strip()
                    if tag:
                        available.add(tag)

        missing: list[str] = []
        for required in required_models:
            req = required.strip()
            if not req:
                continue
            if req in available:
                continue
            if ":" not in req and f"{req}:latest" in available:
                continue
            missing.append(req)

        if missing:
            pull_hint = " && ".join(f"ollama pull {m}" for m in missing)
            return False, f"Missing Ollama model(s): {', '.join(missing)}. Run: {pull_hint}"
        return True, f"Ollama ready at {self._base_url} ({len(available)} model(s))"

    def _get_runnable(
        self, model_name: str, schema: type[BaseModel], num_predict: int, temperature: float
    ) -> Any:
        key = (model_name, schema, num_predict, temperature)
        if key not in self._runnables:
            num_ctx = self.effective_num_ctx()
            strict_schema = _strict_json_schema(schema)
            self._runnables[key] = ChatOllama(
                model=model_name,
                base_url=self._base_url,
                temperature=temperature,
                num_ctx=num_ctx,
                num_predict=num_predict,
                reasoning=False,
                client_kwargs={"timeout": self._timeout},
            ).with_structured_output(strict_schema, method="json_schema", include_raw=True)
        return self._runnables[key]

    async def invoke(
        self,
        prompt: str,
        schema: type[T],
        *,
        model_env: str = "MODEL_EXTRACT",
        num_predict: int | None = None,
    ) -> T:
        """Invoke local ChatOllama sequentially with strict JSON Schema and at most 1 schema-repair retry."""
        name = self.model_name(model_env)
        max_tokens = self.effective_num_predict(schema, num_predict)
        temperature = self.temperature_for(model_env)
        runnable = self._get_runnable(name, schema, max_tokens, temperature)

        async with self._call_lock:
            try:
                parsed, raw = _parse_structured(await runnable.ainvoke(prompt), schema)
            except (ValidationError, ValueError) as exc:
                repair_prompt = (
                    f"{prompt}\n\n"
                    f"Previous output failed schema validation: {str(exc)[:600]}\n"
                    "Return ONLY valid JSON conforming strictly to the required schema."
                )
                parsed, raw = _parse_structured(await runnable.ainvoke(repair_prompt), schema)
            self._record_usage(raw)
            return parsed

    def _record_usage(self, raw: Any) -> None:
        """Count one successful call and its provider-reported tokens (0 when absent)."""
        metadata = getattr(raw, "response_metadata", None) or {}
        usage_meta = getattr(raw, "usage_metadata", None) or {}
        prompt_tokens = int(metadata.get("prompt_eval_count") or usage_meta.get("input_tokens") or 0)
        completion_tokens = int(metadata.get("eval_count") or usage_meta.get("output_tokens") or 0)
        current = self._usage
        self._usage = UsageSnapshot(
            calls=current.calls + 1,
            prompt_tokens=current.prompt_tokens + prompt_tokens,
            completion_tokens=current.completion_tokens + completion_tokens,
        )


def _parse_structured(result: Any, schema: type[T]) -> tuple[T, Any]:
    """Normalize an `include_raw=True` structured result into `(validated_model, raw_message)`."""
    if isinstance(result, dict) and "parsed" in result:
        parsed = result.get("parsed")
        if parsed is None:
            raise ValueError(str(result.get("parsing_error") or "Structured output could not be parsed"))
        return schema.model_validate(parsed), result.get("raw")
    return schema.model_validate(result), result
