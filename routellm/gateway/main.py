"""ASGI entrypoint for uvicorn (uvicorn routellm.gateway.main:app)."""

from __future__ import annotations

import os
from pathlib import Path

from routellm.gateway.app import create_app
from routellm.gateway.config import ConfigStore
from routellm.providers import (
    CircuitBreaker,
    MockProvider,
    OpenAICompatibleExecutor,
    build_mock_control_router,
)

_config_dir = Path(os.environ.get("ROUTELLM_CONFIG_DIR", "config"))
_config_store = ConfigStore(_config_dir)
_mock_provider = MockProvider()
_breaker = CircuitBreaker(config=_config_store.current.policies.breaker)
_executor = OpenAICompatibleExecutor(
    config_store=_config_store,
    breaker=_breaker,
    mock_provider=_mock_provider,
)

app = create_app(
    config_dir=_config_dir,
    config_store=_config_store,
    executor=_executor,
    extra_routers=[build_mock_control_router(_mock_provider)],
)
