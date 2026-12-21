"""Deterministic offline fake provider for Stage 8.1 and automated tests (zero Gemini calls)."""
from decimal import Decimal

from app.ai.gateway import AssistantPrompt, GatewayResponse


class FakeAIProvider:
    """Answers strictly from server-filtered retrieved passages without inventing facts or token costs."""

    def generate(self, prompt: AssistantPrompt) -> GatewayResponse:
        if not prompt.retrieved_passages:
            return GatewayResponse(
                text=(
                    "I could not find a reliable answer in the information I can use here. "
                    "Please check the available pages or ask authorised staff for assistance."
                ),
                sources=[],
                input_tokens=0,
                output_tokens=0,
                cost_inr=Decimal("0.0000"),
                provider_name="fake",
            )

        top = prompt.retrieved_passages[0]
        sources = [
            {"title": p.title, "visibility": p.visibility_label}
            for p in prompt.retrieved_passages[:2]
        ]
        if len(prompt.retrieved_passages) > 1 and prompt.retrieved_passages[1].score >= top.score * 0.65:
            second = prompt.retrieved_passages[1]
            answer = f"{top.content} ({second.title}: {second.content})"
        else:
            answer = top.content

        return GatewayResponse(
            text=answer,
            sources=sources,
            input_tokens=0,
            output_tokens=0,
            cost_inr=Decimal("0.0000"),
            provider_name="fake",
        )
