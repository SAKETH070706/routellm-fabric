"""AI Horde image generation tool satisfying the RouteLLM Tool Protocol."""

from __future__ import annotations

import asyncio
import os
import re
import time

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

_FALLBACK_MODELS: list[str] = ["Cetus-Mix", "AbsoluteReality", "Juggernaut XL"]


def _clean_image_prompt(raw: str) -> str:
    cleaned = _LEAD_IN_RE.sub("", raw.strip()).strip(" .\"'")
    return cleaned if len(cleaned) >= 3 else raw.strip()


class ImageGenerationTool:
    """Async AI Horde Stable Diffusion generator routed via AI_HORDE_API_KEY."""

    name: str = "image_generation"

    def __init__(
        self,
        *,
        enabled: bool = True,
        base_url: str = "https://aihorde.net/api/v2",
        api_key_env: str = "AI_HORDE_API_KEY",
        timeout_s: float = 45.0,
    ) -> None:
        self._enabled = enabled
        self._base_url = base_url.rstrip("/")
        self._api_key_env = api_key_env
        self._timeout_s = timeout_s
        self._cached_models: list[str] = list(_FALLBACK_MODELS)
        self._models_fetched_at: float = 0.0

    async def _pick_fast_models(self, client: httpx.AsyncClient) -> list[str]:
        now = time.monotonic()
        if now - self._models_fetched_at < 60.0 and self._cached_models:
            return self._cached_models
        try:
            resp = await client.get(
                f"{self._base_url}/status/models?type=image",
                timeout=httpx.Timeout(6.0, connect=3.0),
            )
            if resp.status_code == 200 and isinstance(resp.json(), list):
                candidates = [
                    x
                    for x in resp.json()
                    if isinstance(x, dict)
                    and int(x.get("count") or 0) > 0
                    and "nsfw" not in str(x.get("name", "")).lower()
                    and "inpaint" not in str(x.get("name", "")).lower()
                ]
                candidates.sort(
                    key=lambda x: (int(x.get("eta") or 9999), -int(x.get("count") or 0))
                )
                picked = [str(x["name"]) for x in candidates[:3] if x.get("name")]
                if picked:
                    self._cached_models = picked
                    self._models_fetched_at = now
        except Exception:
            pass
        return self._cached_models or list(_FALLBACK_MODELS)

    async def run(self, req: RouteRequest, analysis: AnalysisResult) -> ToolResult:
        """Generate an image via AI Horde using AI_HORDE_API_KEY."""
        if not self._enabled:
            return ToolResult(
                tool=self.name,
                ok=False,
                output="Image generation tool is disabled.",
                untrusted=True,
                cost_usd=0.0,
            )

        api_key = os.environ.get(self._api_key_env, "").strip()
        if not api_key:
            return ToolResult(
                tool=self.name,
                ok=False,
                output=f"Missing {self._api_key_env} for AI Horde image generation.",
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

        headers = {
            "Content-Type": "application/json",
            "apikey": api_key,
            "Client-Agent": "routellm-fabric:0.1.0",
        }

        deadline = time.perf_counter() + self._timeout_s
        try:
            async with httpx.AsyncClient() as client:
                models = await self._pick_fast_models(client)
                submit_resp = await client.post(
                    f"{self._base_url}/generate/async",
                    headers=headers,
                    json={
                        "prompt": prompt,
                        "params": {
                            "width": 512,
                            "height": 512,
                            "steps": 14,
                            "n": 1,
                            "sampler_name": "k_euler_a",
                        },
                        "models": models,
                        "nsfw": False,
                        "r2": True,
                    },
                    timeout=httpx.Timeout(10.0, connect=4.0),
                )
                if submit_resp.status_code not in (200, 202):
                    return ToolResult(
                        tool=self.name,
                        ok=False,
                        output=(
                            f"AI Horde submit error HTTP {submit_resp.status_code}: "
                            f"{submit_resp.text[:200]}"
                        ),
                        untrusted=True,
                        cost_usd=0.0,
                    )

                gen_id = str(submit_resp.json()["id"])
                check_url = f"{self._base_url}/generate/check/{gen_id}"
                status_url = f"{self._base_url}/generate/status/{gen_id}"

                while time.perf_counter() < deadline:
                    rem = deadline - time.perf_counter()
                    if rem <= 0.1:
                        break
                    await asyncio.sleep(min(2.0, max(0.2, rem - 0.1)))
                    rem = deadline - time.perf_counter()
                    if rem <= 0.1:
                        break
                    chk_resp = await client.get(
                        check_url,
                        headers={"Client-Agent": "routellm-fabric:0.1.0"},
                        timeout=httpx.Timeout(min(8.0, rem), connect=3.0),
                    )
                    if chk_resp.status_code >= 500 or chk_resp.status_code == 429:
                        continue
                    chk_data = chk_resp.json()
                    if chk_data.get("faulted") or chk_data.get("is_possible") is False:
                        return ToolResult(
                            tool=self.name,
                            ok=False,
                            output="AI Horde image worker faulted or could not fulfill request.",
                            untrusted=True,
                            cost_usd=0.0,
                        )
                    if chk_data.get("done"):
                        st_resp = await client.get(
                            status_url,
                            headers={"Client-Agent": "routellm-fabric:0.1.0"},
                            timeout=httpx.Timeout(10.0, connect=3.0),
                        )
                        st_data = st_resp.json()
                        gens = st_data.get("generations") or []
                        if not gens or not gens[0].get("img"):
                            return ToolResult(
                                tool=self.name,
                                ok=False,
                                output="AI Horde completed without returning an image.",
                                untrusted=True,
                                cost_usd=0.0,
                            )
                        img_val = str(gens[0]["img"])
                        model_used = str(gens[0].get("model") or "ai-horde")
                        if not img_val.startswith("http"):
                            img_val = f"data:image/webp;base64,{img_val}"
                        md = (
                            f"![{prompt}]({img_val})\n\n"
                            f"Generated via **AI Horde** (`{model_used}`) for prompt: *{prompt}*"
                        )
                        return ToolResult(
                            tool=self.name,
                            ok=True,
                            output=md,
                            untrusted=True,
                            cost_usd=0.0,
                        )

                return ToolResult(
                    tool=self.name,
                    ok=False,
                    output="AI Horde image generation timed out waiting in worker queue.",
                    untrusted=True,
                    cost_usd=0.0,
                )
        except Exception as exc:
            return ToolResult(
                tool=self.name,
                ok=False,
                output=f"AI Horde image generation error: {exc}",
                untrusted=True,
                cost_usd=0.0,
            )
