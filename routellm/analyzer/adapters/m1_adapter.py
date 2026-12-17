"""M1 integration adapter: wires M3 Analyzer, Redactor, Tools, and Router into M1 Gateway."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI

from routellm.analyzer.engine import RequestAnalyzer
from routellm.analyzer.schemas import M3AnalyzeResponse
from routellm.contracts.models import Tool
from routellm.gateway.app import create_app
from routellm.gateway.config import ConfigStore
from routellm.providers import CircuitBreaker, MockProvider, OpenAICompatibleExecutor
from routellm.tools.calculator import CalculatorTool
from routellm.tools.knowledge_search import KnowledgeSearchTool
from routellm.tools.web_search import WebSearchTool


class M1GatewayAdapter:
    """Adapter exposing M3 intelligence metadata and Protocol implementations for M1."""

    def __init__(
        self,
        analyzer: RequestAnalyzer | None = None,
        calculator: CalculatorTool | None = None,
        knowledge_search: KnowledgeSearchTool | None = None,
        web_search: WebSearchTool | None = None,
    ) -> None:
        self.analyzer = analyzer or RequestAnalyzer()
        self.calculator = calculator or CalculatorTool()
        self.knowledge_search = knowledge_search or KnowledgeSearchTool()
        self.web_search = web_search or WebSearchTool(enabled=False)

    def build_tools_map(self) -> dict[str, Tool]:
        """Return Tool Protocol implementations keyed by config/tools.yaml names."""
        return {
            "calculator": self.calculator,
            "kb_retrieval": self.knowledge_search,
            "web_search": self.web_search,
        }

    def to_routing_metadata(self, detailed: M3AnalyzeResponse) -> dict[str, Any]:
        """Format M3 intelligence signals as structured metadata for M1 routing decisions."""
        return {
            "complexity": detailed.complexity.complexity,
            "difficulty": detailed.complexity.difficulty,
            "intent": detailed.intent.intent,
            "task_class": detailed.intent.task_class,
            "privacy_class": detailed.privacy.privacy_class.value,
            "pii_detected": detailed.privacy.pii_detected,
            "pii_categories": detailed.privacy.categories,
            "needs_tools": detailed.tools.needs_tools,
            "pure_arithmetic": detailed.tools.pure_arithmetic,
        }


def create_m3_gateway_app(
    config_dir: Path | str = Path("config"),
    extra_routers: list[APIRouter] | None = None,
    mock_provider: MockProvider | None = None,
) -> FastAPI:
    """Create M1's FastAPI gateway app wired with real M3 Analyzer, Redactor, and Tools.

    Does not modify any M1 file; reuses routellm.gateway.app.create_app directly.
    """
    cfg_store = ConfigStore(config_dir)
    mock = mock_provider or MockProvider()
    breaker = CircuitBreaker(config=cfg_store.current.policies.breaker)
    executor = OpenAICompatibleExecutor(
        config_store=cfg_store,
        breaker=breaker,
        mock_provider=mock,
    )
    adapter = M1GatewayAdapter()
    return create_app(
        config_dir=config_dir,
        config_store=cfg_store,
        analyzer=adapter.analyzer,
        executor=executor,
        tools=adapter.build_tools_map(),
        redactor=adapter.analyzer.redactor,
        extra_routers=extra_routers,
    )
