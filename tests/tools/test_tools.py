"""Tests for M3 tools: safe AST calculator, TF-IDF knowledge search, and web search."""

from __future__ import annotations

from pathlib import Path

import pytest

from routellm.analyzer.engine import RequestAnalyzer
from routellm.contracts.models import Message, PrivacyClass, RouteRequest, Tool
from routellm.tools.calculator import CalculatorSafetyError, CalculatorTool
from routellm.tools.knowledge_search import KnowledgeSearchTool
from routellm.tools.web_search import WebSearchTool, is_safe_public_url


@pytest.mark.asyncio
async def test_calculator_protocol_and_safe_expressions() -> None:
    calc = CalculatorTool()
    assert isinstance(calc, Tool)
    assert calc.evaluate("6 * 7") == "42"
    assert calc.evaluate("(125 * 8) / 5") == "200"
    assert calc.evaluate("sqrt(144) + 3 * 9") == "39"
    assert calc.evaluate("2 ** 10") == "1024"

    analyzer = RequestAnalyzer()
    req = RouteRequest(
        request_id="req_calc_1",
        tenant_id="t1",
        messages=[Message(role="user", content="What is 2^10 + 15?")],
    )
    analysis = await analyzer.analyze(req)
    res = await calc.run(req, analysis)
    assert res.ok is True
    assert res.output == "1039"
    assert res.untrusted is True


@pytest.mark.parametrize(
    "malicious_expr",
    [
        "__import__('os').system('echo pwned')",
        "eval('1+1')",
        "exec('import os')",
        "open('/etc/passwd').read()",
        "(lambda x: x + 1)(5)",
        "[x for x in range(10)]",
        "().__class__.__bases__[0]",
        "2 ** 50000",
        "10 / 0",
        "1 + " * 300,
    ],
)
def test_calculator_rejects_injection_and_unsafe_inputs(malicious_expr: str) -> None:
    calc = CalculatorTool(max_expr_len=256, max_exponent=1000)
    with pytest.raises(CalculatorSafetyError):
        calc.evaluate(malicious_expr)


@pytest.mark.asyncio
async def test_knowledge_search_loads_local_docs_and_scores_tfidf(tmp_path: Path) -> None:
    (tmp_path / "refunds.md").write_text(
        "Customers may request a full refund within 30 days of purchase by contacting support.",
        encoding="utf-8",
    )
    (tmp_path / "shipping.txt").write_text(
        "Standard ground shipping takes 3 to 5 business days across domestic zones.",
        encoding="utf-8",
    )
    kb = KnowledgeSearchTool(knowledge_dir=tmp_path, top_k=2)
    assert isinstance(kb, Tool)
    assert kb.document_count == 2

    hits = kb.search("How many days do I have for a refund?")
    assert len(hits) >= 1
    assert hits[0].source_id == "refunds.md"
    assert hits[0].score > 0.1

    analyzer = RequestAnalyzer()
    req = RouteRequest(
        request_id="req_kb_1",
        tenant_id="t1",
        messages=[Message(role="user", content="Search the docs for refund days")],
    )
    analysis = await analyzer.analyze(req)
    tool_res = await kb.run(req, analysis)
    assert tool_res.ok is True
    assert tool_res.untrusted is True
    assert "refunds.md" in tool_res.output


@pytest.mark.asyncio
async def test_web_search_ssrf_and_privacy_guards() -> None:
    assert is_safe_public_url("https://docs.python.org/3/", ["docs.python.org"]) is True
    assert is_safe_public_url("http://127.0.0.1:8080/admin", ["docs.python.org"]) is False
    assert is_safe_public_url("http://169.254.169.254/latest", []) is False
    assert is_safe_public_url("http://10.0.0.5/secret", []) is False

    web = WebSearchTool(enabled=True)
    analyzer = RequestAnalyzer()
    req = RouteRequest(
        request_id="req_web_1",
        tenant_id="t1",
        messages=[Message(role="user", content="Email user@example.com")],
    )
    analysis = await analyzer.analyze(req)
    analysis = analysis.model_copy(update={"privacy": PrivacyClass.SENSITIVE})
    res = await web.run(req, analysis)
    assert res.ok is False
    assert "PUBLIC" in res.output
