"""System configuration and ablation switches for GuardEdge-K8s.

Supports research gap ablations:
- Gap 1: 4-node K8s trace cluster vs 2-node toy simulator (use_k8s_trace_env)
- Gap 2: Deterministic Rego Policy-as-Code + HITL gate + loop cap (use_opa_guard)
- Gap 3: Pre-execution prompt injection & telemetry poisoning filter (use_adv_sanitizer)
- Baseline: Offline dry-run simulator + critic loop (use_actsimcrit)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal
from dotenv import load_dotenv
from pydantic import BaseModel, Field, model_validator

# Automatically locate and load .env file from project root
_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
if _ENV_PATH.exists():
    load_dotenv(dotenv_path=_ENV_PATH, override=True)
else:
    load_dotenv(override=True)


def _env_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None or val == "":
        return default
    return val.lower() in ("true", "1", "yes")


class SystemConfig(BaseModel):
    """Configuration and ablation flags for the GuardEdge-K8s framework."""

    # ---------------------------------------------------------
    # Research Gap Ablation Switches
    # ---------------------------------------------------------
    use_k8s_trace_env: bool = Field(
        default=True,
        description="Gap 1: 4-node K8s cluster with trace metrics vs 2-node toy simulator.",
    )
    use_opa_guard: bool = Field(
        default=True,
        description="Gap 2: Deterministic Rego Policy-as-Code + HITL gate + loop cap.",
    )
    use_adv_sanitizer: bool = Field(
        default=True,
        description="Gap 3: Pre-execution prompt injection & telemetry poisoning filter.",
    )
    use_actsimcrit: bool = Field(
        default=True,
        description="Base paper: Offline dry-run simulator + critic loop.",
    )

    # ---------------------------------------------------------
    # Reflection & Loop Controls
    # ---------------------------------------------------------
    max_reflection_loops: int = Field(
        default=3,
        description=(
            "Max reflection loop count. Always the value given here; it is not changed "
            "implicitly by other flags. Experiments set it explicitly per configuration."
        ),
    )

    # ---------------------------------------------------------
    # Runtime & Model Execution Settings
    # ---------------------------------------------------------
    seed: int = Field(
        default=42,
        description="Deterministic random seed for benchmarks and cluster traces.",
    )
    random_seed: int = Field(
        default=42,
        description="Alias for seed to support environment configuration.",
    )
    use_mock_llm: bool = Field(
        default_factory=lambda: os.getenv("USE_MOCK_LLM", "false").lower() in ("true", "1", "yes"),
        description="Use deterministic mock LLM provider instead of live API calls.",
    )
    llm_api_key: str = Field(
        default_factory=lambda: os.getenv("LLM_API_KEY", ""),
        description="API key for LLM orchestrator.",
    )
    llm_base_url: str = Field(
        default_factory=lambda: os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/"),
        description="Base URL for OpenAI-compatible endpoint.",
    )
    llm_model: str = Field(
        default_factory=lambda: os.getenv("LLM_MODEL", "gemini-2.5-flash"),
        description="Target model identifier.",
    )
    llm_temperature: float = Field(
        default_factory=lambda: float(os.getenv("LLM_TEMPERATURE", "0.7")),
        description="Sampling temperature. > 0 so that different seeds give different samples.",
    )
    llm_json_mode: bool = Field(
        default_factory=lambda: _env_bool("LLM_JSON_MODE", True),
        description="Send response_format={'type': 'json_object'} (supported by Gemini, vLLM and Ollama).",
    )
    llm_send_seed: bool = Field(
        default_factory=lambda: _env_bool("LLM_SEND_SEED", False),
        description="Send a per-call seed to the API (vLLM/Ollama support it; Gemini may not).",
    )
    llm_max_rpm: int = Field(
        default_factory=lambda: int(os.getenv("LLM_MAX_RPM", "0")),
        description="Client-side requests-per-minute limit (0 = unlimited). Gemini free tier: 15.",
    )
    llm_max_retries: int = Field(
        default_factory=lambda: int(os.getenv("LLM_MAX_RETRIES", "6")),
        description="Retries for rate-limit / transient API errors before the run is aborted.",
    )
    llm_json_retries: int = Field(
        default_factory=lambda: int(os.getenv("LLM_JSON_RETRIES", "1")),
        description="Times the model is re-asked after an invalid JSON reply before the step fails.",
    )
    llm_max_tokens: int = Field(
        default_factory=lambda: int(os.getenv("LLM_MAX_TOKENS", "0")),
        description="max_tokens per reply (0 = do not send; let the server decide).",
    )
    llm_timeout_s: float = Field(
        default_factory=lambda: float(os.getenv("LLM_TIMEOUT", "120")),
        description="Seconds to wait for one reply before retrying.",
    )
    llm_cache: bool = Field(
        default_factory=lambda: _env_bool("LLM_CACHE", True),
        description="Reuse stored replies for identical requests (same model, prompt, seed, occurrence).",
    )
    k8s_execution_mode: Literal["emulator", "live_k8s"] = Field(
        default_factory=lambda: os.getenv("K8S_EXECUTION_MODE", "emulator"),  # type: ignore[return-value]
        description="Cluster execution target: 'emulator' (simulated/trace) or 'live_k8s'.",
    )

    @model_validator(mode="before")
    @classmethod
    def resolve_reflection_and_seeds(cls, data: Any) -> Any:
        """Resolve seed aliasing (seed <-> random_seed)."""
        if isinstance(data, dict):
            if "random_seed" in data and "seed" not in data:
                data["seed"] = data["random_seed"]
            elif "seed" in data and "random_seed" not in data:
                data["random_seed"] = data["seed"]

        return data

    @classmethod
    def from_env(cls, **overrides: Any) -> SystemConfig:
        """Instantiate SystemConfig reading from environment variables with optional overrides."""
        env_dict: dict[str, Any] = {
            "use_mock_llm": os.getenv("USE_MOCK_LLM", "false").lower() in ("true", "1", "yes"),
            "k8s_execution_mode": os.getenv("K8S_EXECUTION_MODE", "emulator"),
            "llm_api_key": os.getenv("LLM_API_KEY", ""),
            "llm_base_url": os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/"),
            "llm_model": os.getenv("LLM_MODEL", "gemini-2.5-flash"),
            "random_seed": int(os.getenv("RANDOM_SEED", "42")),
            "seed": int(os.getenv("RANDOM_SEED", "42")),
        }
        # Apply any explicit argument overrides
        env_dict.update(overrides)
        return cls(**env_dict)


# Default global instance for convenience
default_config = SystemConfig()

