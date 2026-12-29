"""Provider-independent AI gateway, verified Gemini pricing, and error contracts for Stage 8."""
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Protocol

from flask import current_app


class ProviderDisabledError(RuntimeError):
    """Raised when live Gemini requests are not explicitly enabled."""


class ProviderUnavailableError(RuntimeError):
    """Raised when configuration, key, or verified pricing is missing or invalid."""


class ProviderExecutionError(RuntimeError):
    """Raised when a live provider call fails, times out, or returns unverified output/usage."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "provider_error",
        unknown_usage: bool = False,
        actual_input_tokens: int = 0,
        actual_output_tokens: int = 0,
        actual_cost_inr: Decimal | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.unknown_usage = unknown_usage
        self.actual_input_tokens = actual_input_tokens
        self.actual_output_tokens = actual_output_tokens
        self.actual_cost_inr = actual_cost_inr


@dataclass(frozen=True)
class ModelPricing:
    """Official USD per-1M token pricing for verified Gemini models."""

    model: str
    input_usd_per_1m: Decimal
    output_usd_per_1m: Decimal
    source: str


# Official Google Gemini Developer API standard paid-tier rates (USD / 1M tokens).
# Source: https://ai.google.dev/gemini-api/docs/pricing (verified 2026-12-21)
MODEL_PRICING_USD_PER_1M: dict[str, ModelPricing] = {
    "gemini-3.5-flash-lite": ModelPricing(
        model="gemini-3.5-flash-lite",
        input_usd_per_1m=Decimal("0.30"),
        output_usd_per_1m=Decimal("2.50"),
        source="https://ai.google.dev/gemini-api/docs/pricing (verified 2026-12-21)",
    ),
    "gemini-3.1-flash-lite": ModelPricing(
        model="gemini-3.1-flash-lite",
        input_usd_per_1m=Decimal("0.25"),
        output_usd_per_1m=Decimal("1.50"),
        source="https://ai.google.dev/gemini-api/docs/pricing (verified 2026-12-21)",
    ),
    "gemini-2.5-flash-lite": ModelPricing(
        model="gemini-2.5-flash-lite",
        input_usd_per_1m=Decimal("0.10"),
        output_usd_per_1m=Decimal("0.40"),
        source="https://ai.google.dev/gemini-api/docs/pricing (verified 2026-12-21)",
    ),
}

_INR_QUANT = Decimal("0.0001")
_MILLION = Decimal(1000000)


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
class ActionProposal:
    name: str
    arguments: dict[str, object]


@dataclass(frozen=True)
class AssistantPrompt:
    system_instructions: str
    scope: str
    role_label: str
    user_message: str
    history: tuple[AssistantTurn, ...] = ()
    retrieved_passages: tuple[RetrievedPassage, ...] = ()
    available_tools: tuple[dict[str, object], ...] = ()
    company_departments: tuple[str, ...] = ()
    company_slug: str | None = None
    selected_language: str = "auto"
    response_language: str = "en"
    max_input_tokens: int = 6000
    max_output_tokens: int = 500


@dataclass(frozen=True)
class GatewayResponse:
    text: str
    sources: list[dict[str, str]] = field(default_factory=list)
    tool_call: ActionProposal | None = None
    response_language: str = "en"
    input_tokens: int = 0
    output_tokens: int = 0
    cost_inr: Decimal = Decimal("0.0000")
    provider_name: str = "fake"


class AIProvider(Protocol):
    def generate(self, prompt: AssistantPrompt) -> GatewayResponse:
        ...


def normalize_model_name(raw_model: str | None) -> str:
    clean = (raw_model or "").strip().lower()
    return clean.removeprefix("models/")


def get_model_pricing(model_name: str | None) -> ModelPricing:
    key = normalize_model_name(model_name)
    pricing = MODEL_PRICING_USD_PER_1M.get(key)
    if pricing is None:
        raise ProviderUnavailableError(
            "The configured AI model does not have verified pricing and cannot run paid requests."
        )
    return pricing


def validated_cost_factors() -> tuple[Decimal, Decimal]:
    """Validate USD->INR rate (> 0) and conservative safety margin (>= 1.0)."""
    raw_fx = current_app.config.get("ASSISTANT_USD_TO_INR")
    raw_margin = current_app.config.get("ASSISTANT_COST_SAFETY_MARGIN")
    try:
        fx = Decimal(str(raw_fx if raw_fx is not None else "95.0"))
        margin = Decimal(str(raw_margin if raw_margin is not None else "1.25"))
    except (InvalidOperation, ValueError) as exc:
        raise ProviderUnavailableError("Invalid assistant currency/margin configuration.") from exc
    if fx <= 0 or margin < Decimal("1.0"):
        raise ProviderUnavailableError("Invalid assistant currency or safety margin configuration.")
    return fx, margin


def calculate_cost_inr(
    pricing: ModelPricing,
    input_tokens: int,
    output_tokens: int,
    *,
    usd_to_inr: Decimal,
    safety_margin: Decimal,
) -> Decimal:
    """Compute conservative INR cost rounded up to 0.0001 INR."""
    if input_tokens < 0 or output_tokens < 0:
        raise ValueError("Token counts must be non-negative.")
    usd_cost = (
        Decimal(input_tokens) * pricing.input_usd_per_1m
        + Decimal(output_tokens) * pricing.output_usd_per_1m
    ) / _MILLION
    inr_cost = usd_cost * usd_to_inr * safety_margin
    return inr_cost.quantize(_INR_QUANT, rounding=ROUND_CEILING)


def estimate_max_cost_inr(
    prompt: AssistantPrompt,
    pricing: ModelPricing,
    *,
    usd_to_inr: Decimal,
    safety_margin: Decimal,
) -> Decimal:
    """Estimate conservative worst-case request cost before calling the live Gemini API."""
    prompt_chars = (
        len(prompt.system_instructions)
        + len(prompt.user_message)
        + sum(len(t.content) for t in prompt.history)
        + sum(len(p.title) + len(p.content) for p in prompt.retrieved_passages)
        + (sum(len(str(tool)) for tool in prompt.available_tools) if prompt.available_tools else 0)
    )
    upper_in_tokens = max(prompt.max_input_tokens, (prompt_chars // 2) + 256)
    upper_out_tokens = max(1, int(prompt.max_output_tokens))
    return calculate_cost_inr(
        pricing,
        upper_in_tokens,
        upper_out_tokens,
        usd_to_inr=usd_to_inr,
        safety_margin=safety_margin,
    )


def get_provider() -> AIProvider:
    """Resolve configured provider safely; live Gemini requires explicit opt-in, key, and pricing."""
    configured = (current_app.config.get("ASSISTANT_PROVIDER") or "fake").strip().lower()
    if configured == "fake":
        from app.ai.fake_provider import FakeAIProvider

        return FakeAIProvider()

    if configured != "gemini":
        raise ProviderUnavailableError("Assistant provider configuration is not supported.")

    if not bool(current_app.config.get("GEMINI_LIVE_ENABLED")):
        raise ProviderDisabledError("Live Gemini AI is currently disabled by configuration.")

    api_key = (current_app.config.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise ProviderUnavailableError("Live Gemini API credentials are not configured.")

    model = normalize_model_name(current_app.config.get("GEMINI_MODEL"))
    pricing = get_model_pricing(model)
    fx, margin = validated_cost_factors()
    timeout_raw = current_app.config.get("GEMINI_TIMEOUT_SECONDS")
    try:
        timeout_seconds = float(15.0 if timeout_raw is None else timeout_raw)
    except (TypeError, ValueError) as exc:
        raise ProviderUnavailableError("Invalid Gemini timeout configuration.") from exc
    if timeout_seconds <= 0:
        raise ProviderUnavailableError("Invalid Gemini timeout configuration.")

    from app.ai.gemini_provider import GeminiAIProvider

    return GeminiAIProvider(
        api_key=api_key,
        model=pricing.model,
        pricing=pricing,
        timeout_seconds=timeout_seconds,
        usd_to_inr=fx,
        safety_margin=margin,
    )
