"""Explicitly labelled offline mock response generator when no provider is configured."""

from __future__ import annotations

from routellm.analyzer.schemas import M3AnalyzeResponse


class MockResponseGenerator:
    """Produces deterministic, explicitly labelled offline responses without paid APIs."""

    def generate(
        self,
        analysis: M3AnalyzeResponse,
        tool_outputs: dict[str, str] | None = None,
    ) -> str:
        """Generate an explicit offline mock response reflecting intent and tool outputs."""
        intent = analysis.intent.intent
        complexity = analysis.complexity.complexity
        prompt_preview = analysis.normalized_prompt[:100]

        if tool_outputs:
            if "calculator" in tool_outputs and analysis.tools.pure_arithmetic:
                return tool_outputs["calculator"]
            summary_parts = [f"{name}: {out}" for name, out in tool_outputs.items()]
            joined = " | ".join(summary_parts)
            return (
                f"[OFFLINE MOCK RESPONSE | intent={intent} | complexity={complexity}] "
                f"Grounded on tool output ({joined}) for prompt: {prompt_preview}"
            )

        return (
            f"[OFFLINE MOCK RESPONSE | intent={intent} | complexity={complexity}] "
            f"Simulated response (no live provider configured) for: {prompt_preview}"
        )
