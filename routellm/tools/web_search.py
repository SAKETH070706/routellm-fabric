"""Optional web-search tool with SSRF, private-IP, and privacy guards (disabled by default)."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

from routellm.contracts.models import AnalysisResult, PrivacyClass, RouteRequest, ToolResult


def is_safe_public_url(url: str, allowed_domains: list[str]) -> bool:
    """Validate URL scheme, domain allowlist, and block private/loopback IP literals."""
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        return False
    host = parsed.hostname.lower().strip("[]")
    if host in ("localhost", "127.0.0.1", "::1"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return False
    except ValueError:
        pass
    if allowed_domains:
        return any(host == d or host.endswith(f".{d}") for d in allowed_domains)
    return True


class WebSearchTool:
    """Disabled-by-default stubbed web search tool enforcing privacy & domain allowlist."""

    name: str = "web_search"

    def __init__(
        self,
        enabled: bool = False,
        allowed_domains: list[str] | None = None,
    ) -> None:
        self._enabled = enabled
        self._allowed_domains = allowed_domains or ["docs.python.org", "en.wikipedia.org"]

    async def run(self, req: RouteRequest, analysis: AnalysisResult) -> ToolResult:
        if not self._enabled:
            return ToolResult(
                tool=self.name,
                ok=False,
                output="Web search tool is disabled by policy.",
                untrusted=True,
                cost_usd=0.0,
            )
        if analysis.privacy != PrivacyClass.PUBLIC:
            return ToolResult(
                tool=self.name,
                ok=False,
                output="Web search blocked for non-PUBLIC prompt privacy class.",
                untrusted=True,
                cost_usd=0.0,
            )
        return ToolResult(
            tool=self.name,
            ok=False,
            output="Offline mode: live web search is not active.",
            untrusted=True,
            cost_usd=0.0,
        )
