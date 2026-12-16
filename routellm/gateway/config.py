"""Validated YAML configuration loader with hot-reload support (Section 10.3, 10.4, FR-21)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, ValidationError

from routellm.contracts.models import ModelSpec, PolicyProfile


class ProfileWeights(BaseModel):
    tau: float = Field(ge=0.0, le=1.0)
    w_q: float = Field(ge=0.0, le=1.0)
    w_c: float = Field(ge=0.0, le=1.0)
    w_l: float = Field(ge=0.0, le=1.0)


class BucketsConfig(BaseModel):
    low_max: float = 0.35
    mid_max: float = 0.65


class FallbackConfig(BaseModel):
    max_hops: int = Field(3, ge=1, le=10)
    retry_5xx: int = Field(1, ge=0, le=3)
    backoff_ms: list[int] = Field(default_factory=lambda: [200, 400])


class BreakerConfig(BaseModel):
    window: int = 20
    min_calls: int = 10
    error_rate: float = 0.5
    consecutive_failures: int = 5
    open_s: int = 30
    probe_successes: int = 3


class DriftConfig(BaseModel):
    fast: float = 0.2
    slow: float = 0.02
    delta: float = 0.15
    min_obs: int = 30
    consecutive: int = 10


class LearningConfig(BaseModel):
    mode: Literal["exploit", "learn"] = "exploit"
    decay: float = 0.995
    shrink_k: int = 5
    judge_sample_rate: float = 0.10
    judge_spend_cap_ratio: float = 0.10
    drift: DriftConfig = Field(default_factory=DriftConfig)


class SecurityConfig(BaseModel):
    enabled: bool = True
    max_input_chars: int = 32000
    injection_block: float = 0.9
    injection_flag: float = 0.5
    abuse_block: float = 0.9
    compress_ratio_min: float = 0.12


class CacheConfig(BaseModel):
    enabled: bool = True
    threshold: float = 0.97
    ttl_s: int = 3600
    exclude_task_classes: list[str] = Field(default_factory=lambda: ["math", "code", "extract"])


class PoliciesConfig(BaseModel):
    version: int
    router_version: str = "r1.0"
    profiles: dict[PolicyProfile, ProfileWeights]
    buckets: BucketsConfig = Field(default_factory=BucketsConfig)
    fallback: FallbackConfig = Field(
        default_factory=lambda: FallbackConfig(max_hops=3, retry_5xx=1)
    )
    breaker: BreakerConfig = Field(default_factory=BreakerConfig)
    learning: LearningConfig = Field(default_factory=LearningConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    cache: CacheConfig = Field(default_factory=CacheConfig)


class ModelsConfig(BaseModel):
    version: int
    baseline_model: str
    models: list[ModelSpec]


class ToolSettings(BaseModel):
    enabled: bool = True
    timeout_s: float = 2.0
    pure_arithmetic_skips_llm: bool = True
    top_k: int = 4
    require_public_privacy: bool = True


class ToolsConfig(BaseModel):
    version: int
    intent_to_tool: dict[str, str] = Field(default_factory=dict)
    tools: dict[str, ToolSettings] = Field(default_factory=dict)


class AppConfig(BaseModel):
    models: ModelsConfig
    policies: PoliciesConfig
    tools: ToolsConfig


class ConfigStore:
    """Thread-safe configuration store supporting fail-fast load and atomic hot reload."""

    def __init__(self, config_dir: Path | str = Path("config")) -> None:
        self._config_dir = Path(config_dir)
        self._lock = threading.RLock()
        self._current: AppConfig = self._load_from_disk()

    def _load_yaml(self, filename: str) -> dict[str, object]:
        path = self._config_dir / filename
        if not path.exists():
            raise FileNotFoundError(f"Missing required config file: {path}")
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Config file {path} must be a YAML mapping")
        return raw

    def _load_from_disk(self) -> AppConfig:
        models_cfg = ModelsConfig.model_validate(self._load_yaml("models.yaml"))
        policies_cfg = PoliciesConfig.model_validate(self._load_yaml("policies.yaml"))
        tools_cfg = ToolsConfig.model_validate(self._load_yaml("tools.yaml"))
        return AppConfig(models=models_cfg, policies=policies_cfg, tools=tools_cfg)

    @property
    def current(self) -> AppConfig:
        with self._lock:
            return self._current

    def reload(self) -> AppConfig:
        """Validate new config from disk; keep previous config if validation fails."""
        new_cfg = self._load_from_disk()
        with self._lock:
            self._current = new_cfg
            return self._current


__all__ = [
    "AppConfig",
    "BucketsConfig",
    "BreakerConfig",
    "CacheConfig",
    "ConfigStore",
    "DriftConfig",
    "FallbackConfig",
    "LearningConfig",
    "ModelsConfig",
    "PoliciesConfig",
    "ProfileWeights",
    "SecurityConfig",
    "ToolSettings",
    "ToolsConfig",
    "ValidationError",
]
