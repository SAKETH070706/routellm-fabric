"""Cloudflare Workers AI image generation tool (@cf/black-forest-labs/flux-1-schnell)."""

from __future__ import annotations

import base64
import os
import re

import httpx

from routellm.analyzer.preprocessing import latest_user_text
from routellm.contracts.models import AnalysisResult, RouteRequest, ToolResult

_LEAD_IN_RE = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+|would you\s+)?"
    r"(?:create|generate|make|draw|paint|sketch|design|render|produce|show)\s+"
    r"(?:me\s+)?(?:(?:an|a|the)\s+)?"
    r"(?:(?:high[- ]quality|realistic|detailed|vivid|cute|photorealistic)\s+)*"
    r"(?:(?:image|picture|photo|photograph|illustration|artwork|painting|drawing|sketch|"
    r"portrait|wallpaper|logo|icon|avatar|banner|poster|scene|graphic)\s+)?"
    r"(?:(?:of|for|depicting|showing|about)\s+)?",
    re.IGNORECASE,
)

DEFAULT_CF_IMAGE_MODEL = "@cf/black-forest-labs/flux-1-schnell"


def _clean_image_prompt(raw: str) -> str:
    cleaned = _LEAD_IN_RE.sub("", raw.strip()).strip(" .\"'")
    return cleaned if len(cleaned) >= 3 else raw.strip()


class ImageGenerationTool:
    """Image generator backed by Cloudflare Workers AI (@cf/black-forest-labs/flux-1-schnell)."""

    name: str = "image_generation"

    def __init__(
        self,
        *,
        enabled: bool = True,
        model: str = DEFAULT_CF_IMAGE_MODEL,
        account_id_env: str = "CLOUDFLARE_ACCOUNT_ID",
        api_token_env: str = "CLOUDFLARE_API_TOKEN",
        timeout_s: float = 45.0,
    ) -> None:
        self._enabled = enabled
        self._model = model
        self._account_id_env = account_id_env
        self._api_token_env = api_token_env
        self._timeout_s = timeout_s

    async def run(self, req: RouteRequest, analysis: AnalysisResult) -> ToolResult:
        """Generate an image via Cloudflare Workers AI."""
        if not self._enabled:
            return ToolResult(
                tool=self.name,
                ok=False,
                output="Image generation tool is disabled.",
                untrusted=True,
                cost_usd=0.0,
            )

        account_id = os.environ.get(self._account_id_env, "").strip()
        api_token = os.environ.get(self._api_token_env, "").strip()
        if not account_id or not api_token:
            return ToolResult(
                tool=self.name,
                ok=False,
                output=(
                    f"Missing {self._account_id_env} or {self._api_token_env} "
                    f"for Cloudflare Workers AI ({self._model})."
                ),
                untrusted=True,
                cost_usd=0.0,
            )

        raw_prompt = latest_user_text(req.messages)
        prompt = _clean_image_prompt(raw_prompt)
        if not prompt:
            return ToolResult(
                tool=self.name,
                ok=False,
                output="No prompt provided for image generation.",
                untrusted=True,
                cost_usd=0.0,
            )

        url = (
            f"https://api.cloudflare.com/client/v4/accounts/"
            f"{account_id}/ai/run/{self._model}"
        )
        headers = {
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
        }
        payload = {"prompt": prompt, "steps": 4}

        try:
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=httpx.Timeout(self._timeout_s, connect=5.0),
                )

            if resp.status_code != 200:
                return ToolResult(
                    tool=self.name,
                    ok=False,
                    output=(
                        f"Cloudflare Workers AI HTTP {resp.status_code}: "
                        f"{resp.text[:200]}"
                    ),
                    untrusted=True,
                    cost_usd=0.0,
                )

            ctype = resp.headers.get("content-type", "").lower()
            if ctype.startswith("image/"):
                mime = ctype.split(";", 1)[0].strip()
                b64 = base64.b64encode(resp.content).decode("ascii")
            else:
                data = resp.json()
                if not data.get("success", True):
                    errors = data.get("errors") or []
                    return ToolResult(
                        tool=self.name,
                        ok=False,
                        output=f"Cloudflare Workers AI error: {errors}",
                        untrusted=True,
                        cost_usd=0.0,
                    )
                b64 = str((data.get("result") or {}).get("image") or "").strip()
                if not b64:
                    return ToolResult(
                        tool=self.name,
                        ok=False,
                        output="Cloudflare Workers AI returned an empty image payload.",
                        untrusted=True,
                        cost_usd=0.0,
                    )
                mime = "image/png" if b64.startswith("iVBOR") else "image/jpeg"

            data_uri = f"data:{mime};base64,{b64}"
            md = (
                f"![{prompt}]({data_uri})\n\n"
                f"Generated via **Cloudflare Workers AI** (`{self._model}`) "
                f"for prompt: *{prompt}*"
            )
            return ToolResult(
                tool=self.name,
                ok=True,
                output=md,
                untrusted=True,
                cost_usd=0.0,
            )
        except Exception as exc:
            return ToolResult(
                tool=self.name,
                ok=False,
                output=f"Cloudflare Workers AI image error: {exc}",
                untrusted=True,
                cost_usd=0.0,
            )
