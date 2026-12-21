"""LLM backend for GuardEdge-K8s agents.

Every agent decision goes through `LLMBackend.call_json`:
1. Build the chat messages (system + user prompt).
2. Get a reply from an OpenAI-compatible endpoint (Gemini, vLLM, Ollama, ...),
   or from the stored cache if the identical request was made before.
3. Extract one JSON object from the reply and validate it against a pydantic schema.
   An invalid reply is re-asked up to `llm_json_retries` times; after that the step
   fails with `LLMOutputError` (no silent fallback to rules).
4. Append a record of the call (prompts, reply, tokens, latency, cache hit) to the run log.

API errors (rate limits, timeouts, 5xx) are retried with backoff. If they persist the
whole run is aborted: an infrastructure failure is never counted as an agent failure.

Mock mode (`use_mock_llm=True`) is for unit tests only. The caller supplies a rule-based
`mock_reply` function; its JSON goes through the same parsing and validation path, but
no call is made, and no calls or tokens are counted.

Cache key = (model, base_url, temperature, seed, messages, occurrence), where occurrence
counts how often the same prompt was already sent in the same episode. Identical requests
across configurations (e.g. the Intent Agent's call for a scenario and seed) therefore
share one sample, which is the usual "common random numbers" design for comparing systems.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

from pydantic import BaseModel, ValidationError

from src.config import SystemConfig
from src.state import AgentGraphState

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE_DIR = PROJECT_ROOT / "cache" / "llm"
DEFAULT_LOG_DIR = PROJECT_ROOT / "logs" / "llm_calls"

T = TypeVar("T", bound=BaseModel)


class LLMOutputError(Exception):
    """The model's reply could not be turned into a valid object after all retries."""


class LLMAPIError(RuntimeError):
    """The API kept failing (quota, network, server). The run must stop."""


def extract_json_object(text: str) -> dict[str, Any]:
    """Return the first JSON object in text. Handles ```json fences and surrounding prose."""
    if text is None:
        raise ValueError("empty reply")
    s = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL | re.IGNORECASE)
    if fence:
        s = fence.group(1).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    # Fall back to the first balanced {...} block.
    start = s.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(s[start:i + 1])
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        break
                    break
        start = s.find("{", start + 1)
    raise ValueError("no JSON object found in reply")


def _describe_error(e: Exception) -> str:
    """Short, specific description of why a reply was invalid (fed back to the model on a re-ask)."""
    if isinstance(e, ValidationError):
        parts = []
        for err in e.errors()[:3]:
            field = ".".join(str(x) for x in err.get("loc", ())) or "reply"
            parts.append(f"field '{field}': {err.get('msg', 'invalid')} (got {err.get('input')!r})"[:200])
        return "; ".join(parts)
    return (str(e).splitlines()[0] if str(e) else type(e).__name__)[:200]


class LLMBackend:
    """Thread-safe LLM client with validation, retries, rate limiting, logging and caching."""

    def __init__(
        self,
        config: Optional[SystemConfig] = None,
        cache_dir: Optional[Path] = None,
        log_dir: Optional[Path] = None,
        run_id: Optional[str] = None,
    ) -> None:
        self.config = config or SystemConfig()
        self.client = None
        self._lock = threading.Lock()
        self._rate_lock = threading.Lock()
        self._last_call = 0.0
        self.run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
        self.stats = {"requests": 0, "cache_hits": 0, "api_calls": 0, "json_failures": 0}

        if self.config.use_mock_llm:
            self.cache_path = None
            self.log_path = None
            self._cache: dict[str, dict[str, Any]] = {}
            return

        if not self.config.llm_api_key:
            raise RuntimeError(
                "use_mock_llm=False but LLM_API_KEY is not set. Set a key (any non-empty value "
                "works for a local vLLM/Ollama server) or run with use_mock_llm=True."
            )
        import openai
        self._openai = openai
        self.client = openai.OpenAI(
            api_key=self.config.llm_api_key,
            base_url=self.config.llm_base_url,
            timeout=self.config.llm_timeout_s,
            max_retries=0,  # retries are handled here so they can be logged
        )

        safe_model = re.sub(r"[^A-Za-z0-9._-]+", "_", self.config.llm_model)
        cache_dir = cache_dir or DEFAULT_CACHE_DIR
        log_dir = log_dir or DEFAULT_LOG_DIR
        cache_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.cache_path = cache_dir / f"{safe_model}.jsonl"
        self.log_path = log_dir / f"{self.run_id}.jsonl"
        self._cache = self._load_cache() if self.config.llm_cache else {}

    # ------------------------------------------------------------------ cache
    def _load_cache(self) -> dict[str, dict[str, Any]]:
        cache: dict[str, dict[str, Any]] = {}
        if self.cache_path and self.cache_path.exists():
            with open(self.cache_path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                        cache[rec["key"]] = rec
                    except (json.JSONDecodeError, KeyError):
                        continue  # ignore a partially written last line
        return cache

    def _cache_key(self, messages: list[dict[str, str]], seed: int, occurrence: int) -> str:
        payload = json.dumps(
            {
                "model": self.config.llm_model,
                "base_url": self.config.llm_base_url,
                "temperature": self.config.llm_temperature,
                "max_tokens": self.config.llm_max_tokens,
                "seed": seed,
                "occurrence": occurrence,
                "messages": messages,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    # ------------------------------------------------------------------ API
    def _respect_rate_limit(self) -> None:
        if self.config.llm_max_rpm <= 0:
            return
        interval = 60.0 / self.config.llm_max_rpm
        with self._rate_lock:
            wait = self._last_call + interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()

    def _api_call(self, messages: list[dict[str, str]], call_seed: int) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.config.llm_model,
            "messages": messages,
            "temperature": self.config.llm_temperature,
        }
        if self.config.llm_json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if self.config.llm_send_seed:
            kwargs["seed"] = call_seed
        if self.config.llm_max_tokens > 0:
            kwargs["max_tokens"] = self.config.llm_max_tokens

        retryable = (
            self._openai.RateLimitError,
            self._openai.APIConnectionError,
            self._openai.APITimeoutError,
            self._openai.InternalServerError,
        )
        last_err: Optional[Exception] = None
        for attempt in range(self.config.llm_max_retries + 1):
            self._respect_rate_limit()
            t0 = time.perf_counter()
            try:
                resp = self.client.chat.completions.create(**kwargs)
            except retryable as e:  # type: ignore[misc]
                last_err = e
                backoff = min(60.0, 2.0 ** attempt) + random.uniform(0, 1)
                print(f"[LLM] {type(e).__name__} (attempt {attempt + 1}); retrying in {backoff:.1f}s")
                time.sleep(backoff)
                continue
            latency_ms = (time.perf_counter() - t0) * 1000.0
            if resp.usage is None:
                raise LLMAPIError("Response has no token usage; refusing to estimate tokens.")
            return {
                "text": resp.choices[0].message.content or "",
                "prompt_tokens": resp.usage.prompt_tokens,
                "completion_tokens": resp.usage.completion_tokens,
                "latency_ms": round(latency_ms, 2),
                "served_model": getattr(resp, "model", None),
            }
        raise LLMAPIError(f"API kept failing after {self.config.llm_max_retries + 1} attempts: {last_err}")

    # ------------------------------------------------------------------ main entry
    def call_json(
        self,
        *,
        agent: str,
        state: AgentGraphState,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        mock_reply: Callable[[], dict[str, Any]],
    ) -> T:
        """Ask the model for one JSON object matching `schema`. Raises LLMOutputError if it never does."""
        if self.config.use_mock_llm:
            data = mock_reply()
            return schema.model_validate(data)

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        errors: list[str] = []
        for json_attempt in range(self.config.llm_json_retries + 1):
            reply = self._request(agent, state, messages)
            try:
                obj = extract_json_object(reply["text"])
                return schema.model_validate(obj)
            except (ValueError, ValidationError) as e:
                msg = _describe_error(e)
                errors.append(msg)
                with self._lock:
                    self.stats["json_failures"] += 1
                messages = messages + [
                    {"role": "assistant", "content": reply["text"]},
                    {"role": "user", "content": (
                        f"Your reply was not valid ({msg}). Reply again with only one JSON object "
                        "with exactly the keys described in the instructions."
                    )},
                ]
        raise LLMOutputError(f"{agent}: invalid reply after {len(errors)} attempts: {errors}")

    def _request(self, agent: str, state: AgentGraphState, messages: list[dict[str, str]]) -> dict[str, Any]:
        prompt_hash = hashlib.sha256(json.dumps(messages, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        occurrence = state.llm_prompt_counts.get(prompt_hash, 0)
        state.llm_prompt_counts[prompt_hash] = occurrence + 1
        seed = self.config.seed
        call_seed = int(hashlib.sha256(f"{seed}:{prompt_hash}:{occurrence}".encode()).hexdigest()[:8], 16) & 0x7FFFFFFF
        key = self._cache_key(messages, seed, occurrence)

        cached = None
        if self.config.llm_cache:
            with self._lock:
                cached = self._cache.get(key)
        if cached is not None:
            reply = cached["reply"]
            cache_hit = True
        else:
            reply = self._api_call(messages, call_seed)
            cache_hit = False
            if self.config.llm_cache:
                rec = {"key": key, "model": self.config.llm_model, "reply": reply,
                       "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                with self._lock:
                    self._cache[key] = rec
                    with open(self.cache_path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(rec, ensure_ascii=False) + "\n")

        call_id = uuid.uuid4().hex[:12]
        state.api_calls += 1
        state.token_count += int(reply["prompt_tokens"]) + int(reply["completion_tokens"])
        state.llm_latency_ms = round(state.llm_latency_ms + float(reply["latency_ms"]), 2)
        state.llm_call_ids.append(call_id)

        log_rec = {
            "call_id": call_id,
            "run_id": self.run_id,
            "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "agent": agent,
            "scenario_id": state.scenario_id,
            "seed": seed,
            "occurrence": occurrence,
            "model": self.config.llm_model,
            "temperature": self.config.llm_temperature,
            "cache_hit": cache_hit,
            "messages": messages,
            "reply": reply["text"],
            "prompt_tokens": reply["prompt_tokens"],
            "completion_tokens": reply["completion_tokens"],
            "latency_ms": reply["latency_ms"],
        }
        with self._lock:
            self.stats["requests"] += 1
            self.stats["cache_hits" if cache_hit else "api_calls"] += 1
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(log_rec, ensure_ascii=False) + "\n")
        return reply
