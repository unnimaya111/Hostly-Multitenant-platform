"""Provider-independent AI gateway contract for Stage 8."""
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from flask import current_app


class ProviderUnavailableError(RuntimeError):
    """Raised when no configured provider is available or an upstream call fails."""


@dataclass(frozen=True)
class RetrievedPassage:
    title: str
    visibility_label: str
    content: str
    source_kind: str  # "knowledge" | "guide"
    score: float = 0.0


@dataclass(frozen=True)
class AssistantTurn:
    role: str
    content: str


@dataclass(frozen=True)
class AssistantPrompt:
    system_instructions: str
    scope: str
    role_label: str
    user_message: str
    history: tuple[AssistantTurn, ...] = ()
    retrieved_passages: tuple[RetrievedPassage, ...] = ()
    max_input_tokens: int = 6000
    max_output_tokens: int = 500


@dataclass(frozen=True)
class GatewayResponse:
    text: str
    sources: list[dict[str, str]] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_inr: Decimal = Decimal("0.0000")
    provider_name: str = "fake"


class AIProvider(Protocol):
    def generate(self, prompt: AssistantPrompt) -> GatewayResponse:
        ...


def get_provider() -> AIProvider:
    """Return the configured provider. Stage 8.1 runs the deterministic fake provider only."""
    configured = (current_app.config.get("ASSISTANT_PROVIDER") or "fake").strip().lower()
    if configured == "fake":
        from app.ai.fake_provider import FakeAIProvider

        return FakeAIProvider()
    raise ProviderUnavailableError(
        "Live AI provider integration is scheduled for Stage 8.2. Falling back to approved knowledge search."
    )
