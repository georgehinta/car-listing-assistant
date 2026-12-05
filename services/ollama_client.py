"""Minimal Ollama client over the HTTP API. Standard library only.

Every call is non-streaming and returns a ChatResult with the text plus the
token counts and timings Ollama reports, so agents and benchmarks can log them.

Example:
    from services.config import load_config
    from services.ollama_client import OllamaClient

    client = OllamaClient.from_config(load_config())
    result = client.chat([{"role": "user", "content": "Hello"}])
    print(result.text, result.prompt_tokens, result.output_tokens, result.latency_ms)
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Sequence

from services.config import Config

NS_PER_MS = 1_000_000


class OllamaError(RuntimeError):
    """Ollama could not be reached or returned an error."""


class InputTooLargeError(ValueError):
    """The estimated prompt size exceeds the configured input-token budget."""


class InvalidJSONError(ValueError):
    """The model was asked for JSON but returned text that does not parse."""

    def __init__(self, message: str, result: "ChatResult"):
        super().__init__(message)
        self.result = result


def estimate_tokens(text: str) -> int:
    """Rough pre-call estimate (about 4 characters per token). Ollama reports the real count after the call."""
    return math.ceil(len(text) / 4)


def _ns_to_ms(value: Any) -> float:
    return round((value or 0) / NS_PER_MS, 1)


@dataclass(frozen=True)
class ChatResult:
    model: str
    text: str
    thinking: str
    done_reason: str
    prompt_tokens: int
    output_tokens: int
    latency_ms: float          # wall clock, measured by this client
    total_ms: float            # Ollama total_duration
    load_ms: float             # time spent loading the model into memory
    prompt_eval_ms: float
    eval_ms: float
    raw: dict = field(repr=False, compare=False)

    @property
    def output_tokens_per_second(self) -> float:
        return round(self.output_tokens / (self.eval_ms / 1000), 2) if self.eval_ms else 0.0

    @property
    def prompt_tokens_per_second(self) -> float:
        return round(self.prompt_tokens / (self.prompt_eval_ms / 1000), 2) if self.prompt_eval_ms else 0.0

    @property
    def truncated(self) -> bool:
        """True when generation stopped at the output-token cap rather than finishing."""
        return self.done_reason == "length"

    def json(self) -> Any:
        try:
            return json.loads(self.text)
        except json.JSONDecodeError as exc:
            raise InvalidJSONError(f"Model output is not valid JSON: {exc}", self) from None


class OllamaClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        default_model: str = "qwen3:8b",
        keep_alive: str = "5m",
        timeout_seconds: float = 300,
        max_input_tokens: int | None = 2000,
        max_output_tokens: int | None = 600,
    ):
        self.base_url = base_url.rstrip("/")
        self.default_model = default_model
        self.keep_alive = keep_alive
        self.timeout_seconds = timeout_seconds
        self.max_input_tokens = max_input_tokens
        self.max_output_tokens = max_output_tokens

    @classmethod
    def from_config(cls, config: Config) -> "OllamaClient":
        return cls(
            base_url=config.ollama_base_url,
            default_model=config.default_model,
            keep_alive=config.keep_alive,
            timeout_seconds=config.timeout_seconds,
            max_input_tokens=config.max_input_tokens,
            max_output_tokens=config.max_output_tokens,
        )

    # ---- HTTP -------------------------------------------------------------

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            try:
                detail = json.loads(detail).get("error", detail)
            except (json.JSONDecodeError, AttributeError):
                pass
            raise OllamaError(f"Ollama {method} {path} returned HTTP {exc.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            reason = getattr(exc, "reason", exc)
            raise OllamaError(f"Cannot reach Ollama at {self.base_url}: {reason}") from None
        try:
            return json.loads(body) if body else {}
        except json.JSONDecodeError:
            raise OllamaError(f"Ollama {method} {path} returned non-JSON: {body[:200]!r}") from None

    # ---- API --------------------------------------------------------------

    def version(self) -> str:
        return self._request("GET", "/api/version").get("version", "")

    def list_models(self) -> list[str]:
        return [m["name"] for m in self._request("GET", "/api/tags").get("models", [])]

    def loaded_models(self) -> list[dict]:
        """Models currently in memory, with `size` and `size_vram` in bytes (from /api/ps)."""
        return self._request("GET", "/api/ps").get("models", [])

    def unload(self, model: str) -> None:
        """Release a model from memory now instead of waiting for keep_alive to expire."""
        self._request("POST", "/api/generate", {"model": model, "keep_alive": 0})

    def chat(
        self,
        messages: Sequence[dict],
        *,
        model: str | None = None,
        system: str | None = None,
        format: str | dict | None = None,
        think: bool = False,
        max_output_tokens: int | None = None,
        options: dict | None = None,
        keep_alive: str | None = None,
    ) -> ChatResult:
        """Send one chat request.

        `format` is "json" or a JSON schema dict for structured output. `think` defaults
        to False because qwen3's reasoning tokens cost time and are not needed for drafts.
        """
        all_messages = ([{"role": "system", "content": system}] if system else []) + list(messages)
        if self.max_input_tokens:
            estimate = sum(estimate_tokens(str(m.get("content", ""))) for m in all_messages)
            if estimate > self.max_input_tokens:
                raise InputTooLargeError(
                    f"Prompt is about {estimate} tokens; the budget is {self.max_input_tokens} (MAX_INPUT_TOKENS)"
                )

        merged_options = dict(options or {})
        cap = max_output_tokens or self.max_output_tokens
        if cap:
            merged_options.setdefault("num_predict", cap)

        payload: dict[str, Any] = {
            "model": model or self.default_model,
            "messages": all_messages,
            "stream": False,
            "think": think,
            "keep_alive": keep_alive or self.keep_alive,
        }
        if format is not None:
            payload["format"] = format
        if merged_options:
            payload["options"] = merged_options

        started = time.perf_counter()
        data = self._request("POST", "/api/chat", payload)
        latency_ms = round((time.perf_counter() - started) * 1000, 1)

        message = data.get("message") or {}
        return ChatResult(
            model=data.get("model", payload["model"]),
            text=message.get("content", ""),
            thinking=message.get("thinking", ""),
            done_reason=data.get("done_reason", ""),
            prompt_tokens=data.get("prompt_eval_count", 0) or 0,
            output_tokens=data.get("eval_count", 0) or 0,
            latency_ms=latency_ms,
            total_ms=_ns_to_ms(data.get("total_duration")),
            load_ms=_ns_to_ms(data.get("load_duration")),
            prompt_eval_ms=_ns_to_ms(data.get("prompt_eval_duration")),
            eval_ms=_ns_to_ms(data.get("eval_duration")),
            raw=data,
        )

    def generate(self, prompt: str, **kwargs: Any) -> ChatResult:
        """Convenience wrapper: one user message."""
        return self.chat([{"role": "user", "content": prompt}], **kwargs)
