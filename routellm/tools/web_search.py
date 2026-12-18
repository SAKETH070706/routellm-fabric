"""Optional web-search tool with SSRF, private-IP, and privacy guards."""

from __future__ import annotations

import html
import ipaddress
import re
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from routellm.analyzer.preprocessing import latest_user_text
from routellm.contracts.models import AnalysisResult, PrivacyClass, RouteRequest, ToolResult

_RESULT_LINK_RE = re.compile(
    r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_RESULT_SNIPPET_RE = re.compile(
    r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>|<div[^>]*class="result__snippet"[^>]*>(.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")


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


def _strip_html(raw: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub(" ", raw)).split())


def _extract_target_url(href: str) -> str:
    decoded = html.unescape(href)
    if "uddg=" in decoded:
        parsed = urlparse(decoded)
        qs = parse_qs(parsed.query)
        if "uddg" in qs and qs["uddg"]:
            return unquote(qs["uddg"][0])
    if decoded.startswith("//"):
        return f"https:{decoded}"
    return decoded


class WebSearchTool:
    """Privacy-checked live web search tool enforcing SSRF & domain allowlist guards."""

    name: str = "web_search"

    def __init__(
        self,
        enabled: bool = False,
        allowed_domains: list[str] | None = None,
        timeout_s: float = 4.5,
    ) -> None:
        self._enabled = enabled
        self._allowed_domains = allowed_domains or [
            "docs.python.org",
            "en.wikipedia.org",
            "html.duckduckgo.com",
            "api.duckduckgo.com",
        ]
        self._timeout_s = timeout_s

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

        query = latest_user_text(req.messages).strip()
        if not query:
            return ToolResult(
                tool=self.name,
                ok=False,
                output="Empty web search query.",
                untrusted=True,
                cost_usd=0.0,
            )

        ddg_html_url = "https://html.duckduckgo.com/html/"
        if not is_safe_public_url(ddg_html_url, self._allowed_domains):
            return ToolResult(
                tool=self.name,
                ok=False,
                output="Web search endpoint blocked by URL policy.",
                untrusted=True,
                cost_usd=0.0,
            )

        lines: list[str] = []
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_s,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0 RouteLLM-Fabric/1.0"},
            ) as client:
                resp = await client.post(ddg_html_url, data={"q": query})
                if resp.status_code == 200:
                    titles = _RESULT_LINK_RE.findall(resp.text)
                    snippets = _RESULT_SNIPPET_RE.findall(resp.text)
                    for idx, (href, raw_title) in enumerate(titles[:4]):
                        title = _strip_html(raw_title)
                        url = _extract_target_url(href)
                        snip_pair = snippets[idx] if idx < len(snippets) else ("", "")
                        snippet = _strip_html(snip_pair[0] or snip_pair[1])
                        if title:
                            lines.append(f"[{idx + 1}] {title} ({url}): {snippet}")

                if not lines and is_safe_public_url(
                    "https://api.duckduckgo.com/", self._allowed_domains
                ):
                    api_resp = await client.get(
                        "https://api.duckduckgo.com/",
                        params={
                            "q": query,
                            "format": "json",
                            "no_html": 1,
                            "skip_disambig": 1,
                        },
                    )
                    if api_resp.status_code == 200:
                        data = api_resp.json()
                        abstract = str(data.get("AbstractText") or "").strip()
                        abstract_url = str(data.get("AbstractURL") or "").strip()
                        if abstract:
                            lines.append(f"[1] {abstract} ({abstract_url})")
                        for topic in (data.get("RelatedTopics") or [])[:3]:
                            if isinstance(topic, dict) and topic.get("Text"):
                                lines.append(
                                    f"- {topic['Text']} ({topic.get('FirstURL', '')})"
                                )
        except Exception as exc:
            return ToolResult(
                tool=self.name,
                ok=False,
                output=f"Web search unavailable: {exc}",
                untrusted=True,
                cost_usd=0.0,
            )

        if not lines:
            return ToolResult(
                tool=self.name,
                ok=False,
                output="No web search results found.",
                untrusted=True,
                cost_usd=0.0,
            )

        return ToolResult(
            tool=self.name,
            ok=True,
            output="\n".join(lines),
            untrusted=True,
            cost_usd=0.0,
        )
