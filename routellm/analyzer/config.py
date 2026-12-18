"""M3 configuration loader integrating policies.yaml, tools.yaml, and env vars."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field


class M3Settings(BaseModel):
    """Runtime settings for M3 intelligence, privacy, tools, and cache."""

    analyzer_version: str = "m3-v1.0"
    analyzer_mode: Literal["auto", "fast", "learned"] = "auto"
    config_dir: Path = Path("config")
    labels_dir: Path = Path("data/labels")
    knowledge_dir: Path = Path("data/labels/knowledge")

    # Cache & Redis
    redis_url: str | None = None
    cache_enabled: bool = True
    exact_cache_version: str = "v1"
    semantic_cache_version: str = "v1"
    semantic_threshold: float = Field(default=0.90, ge=0.0, le=1.0)
    cache_ttl_s: int = Field(default=3600, ge=1)
    max_memory_cache_entries: int = Field(default=1024, ge=16)
    exclude_task_classes: list[str] = Field(default_factory=lambda: ["math", "code", "extract"])

    # Embeddings
    embedding_model_name: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_dim: int = 384
    enable_sentence_transformers: bool = True

    # Privacy optional NLP engines
    enable_spacy_ner: bool = True
    enable_presidio: bool = True

    # Tools
    calculator_enabled: bool = True
    calculator_timeout_s: float = 1.0
    calculator_max_expr_len: int = 512
    calculator_max_exponent: int = 1000
    calculator_pure_arithmetic_skips_llm: bool = True

    kb_enabled: bool = True
    kb_timeout_s: float = 2.0
    kb_top_k: int = 4

    web_search_enabled: bool = False
    web_search_timeout_s: float = 5.0
    web_search_require_public_privacy: bool = True
    web_search_allowed_domains: list[str] = Field(
        default_factory=lambda: ["docs.python.org", "en.wikipedia.org"]
    )
    image_generation_enabled: bool = True
    image_generation_timeout_s: float = 45.0
    image_generation_require_public_privacy: bool = True

    @classmethod
    def from_env_and_configs(cls, config_dir: Path | str | None = None) -> M3Settings:
        """Build M3Settings from config/*.yaml and environment variables."""
        cfg_path = Path(config_dir or os.environ.get("ROUTELLM_CONFIG_DIR", "config"))
        kwargs: dict[str, object] = {"config_dir": cfg_path}

        policies_file = cfg_path / "policies.yaml"
        if policies_file.exists():
            raw_pol = yaml.safe_load(policies_file.read_text(encoding="utf-8"))
            if isinstance(raw_pol, dict) and isinstance(raw_pol.get("cache"), dict):
                cache_cfg = raw_pol["cache"]
                if "enabled" in cache_cfg:
                    kwargs["cache_enabled"] = bool(cache_cfg["enabled"])
                if "ttl_s" in cache_cfg:
                    kwargs["cache_ttl_s"] = int(cache_cfg["ttl_s"])
                if "exclude_task_classes" in cache_cfg and isinstance(
                    cache_cfg["exclude_task_classes"], list
                ):
                    kwargs["exclude_task_classes"] = [
                        str(x) for x in cache_cfg["exclude_task_classes"]
                    ]
                if "threshold" in cache_cfg:
                    # Respect policies.yaml threshold unless explicitly overridden by M3 env var
                    kwargs["semantic_threshold"] = float(cache_cfg["threshold"])

        tools_file = cfg_path / "tools.yaml"
        if tools_file.exists():
            raw_tools = yaml.safe_load(tools_file.read_text(encoding="utf-8"))
            if isinstance(raw_tools, dict) and isinstance(raw_tools.get("tools"), dict):
                tools_map = raw_tools["tools"]
                calc = tools_map.get("calculator")
                if isinstance(calc, dict):
                    kwargs["calculator_enabled"] = bool(calc.get("enabled", True))
                    kwargs["calculator_timeout_s"] = float(calc.get("timeout_s", 1.0))
                    kwargs["calculator_pure_arithmetic_skips_llm"] = bool(
                        calc.get("pure_arithmetic_skips_llm", True)
                    )
                kb = tools_map.get("kb_retrieval")
                if isinstance(kb, dict):
                    kwargs["kb_enabled"] = bool(kb.get("enabled", True))
                    kwargs["kb_timeout_s"] = float(kb.get("timeout_s", 2.0))
                    kwargs["kb_top_k"] = int(kb.get("top_k", 4))
                web = tools_map.get("web_search")
                if isinstance(web, dict):
                    kwargs["web_search_enabled"] = bool(web.get("enabled", False))
                    kwargs["web_search_timeout_s"] = float(web.get("timeout_s", 5.0))
                    kwargs["web_search_require_public_privacy"] = bool(
                        web.get("require_public_privacy", True)
                    )
                img = tools_map.get("image_generation")
                if isinstance(img, dict):
                    kwargs["image_generation_enabled"] = bool(img.get("enabled", True))
                    kwargs["image_generation_timeout_s"] = float(img.get("timeout_s", 45.0))
                    kwargs["image_generation_require_public_privacy"] = bool(
                        img.get("require_public_privacy", True)
                    )

        if env_redis := os.environ.get("REDIS_URL") or os.environ.get("ROUTELLM_REDIS_URL"):
            kwargs["redis_url"] = env_redis
        if env_thresh := os.environ.get("ROUTELLM_M3_SEMANTIC_THRESHOLD"):
            kwargs["semantic_threshold"] = float(env_thresh)
        if env_mode := os.environ.get("ROUTELLM_M3_MODE"):
            if env_mode in ("auto", "fast", "learned"):
                kwargs["analyzer_mode"] = env_mode
        if env_emb := os.environ.get("ROUTELLM_M3_EMBEDDING_MODEL"):
            kwargs["embedding_model_name"] = env_emb
        if os.environ.get("ROUTELLM_M3_ENABLE_ST", "").lower() in ("0", "false", "no"):
            kwargs["enable_sentence_transformers"] = False
        if os.environ.get("ROUTELLM_M3_ENABLE_SPACY", "").lower() in ("0", "false", "no"):
            kwargs["enable_spacy_ner"] = False
        if os.environ.get("ROUTELLM_M3_ENABLE_PRESIDIO", "").lower() in ("0", "false", "no"):
            kwargs["enable_presidio"] = False
        if env_kb := os.environ.get("ROUTELLM_M3_KB_DIR"):
            kwargs["knowledge_dir"] = Path(env_kb)
        if env_labels := os.environ.get("ROUTELLM_M3_LABELS_PATH"):
            kwargs["labels_dir"] = Path(env_labels)

        return cls.model_validate(kwargs)
