"""Stage 8.5 ML task specifications, closed class inventories, and trusted artefact path resolution."""
from dataclasses import dataclass
from pathlib import Path

from flask import current_app, has_app_context

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC_ROOT = (PROJECT_ROOT / "app" / "static").resolve()

MODEL_VERSION = "v1"
RANDOM_SEED = 42


@dataclass(frozen=True)
class TaskSpec:
    name: str
    display_name: str
    labels: tuple[str, ...]
    description: str
    advisory_note: str


TASK_SPECS: dict[str, TaskSpec] = {
    "visitor_intent": TaskSpec(
        name="visitor_intent",
        display_name="Visitor intent classification",
        labels=(
            "appointment_enquiry",
            "appointment_availability",
            "appointment_request",
            "appointment_rescheduling",
            "appointment_cancellation",
            "company_information",
            "department_enquiry",
            "recruitment_enquiry",
            "reception_check_in",
            "general_enquiry",
        ),
        description="Classifies visitor and public assistant messages into 10 Hostly intent classes.",
        advisory_note="Advisory signal only; never authorises actions or bypasses confirmation.",
    ),
    "department_category": TaskSpec(
        name="department_category",
        display_name="Department category suggestion",
        labels=("HR", "Finance", "IT", "Administration", "General"),
        description="Maps visitor inquiry text to a generic department category for tenant-scoped lookup.",
        advisory_note="Maps strictly to active departments owned by the current company; falls back to General.",
    ),
    "faq_category": TaskSpec(
        name="faq_category",
        display_name="FAQ category classification",
        labels=(
            "Appointments",
            "Company information",
            "Departments",
            "Working hours",
            "Recruitment",
            "Reception",
            "Visitor guidance",
            "General information",
        ),
        description="Categorises questions into 8 Hostly FAQ domains alongside retrieval.",
        advisory_note="Advisory categorisation only; never bypasses tenant or knowledge visibility rules.",
    ),
    "sentiment": TaskSpec(
        name="sentiment",
        display_name="Sentiment analysis",
        labels=("Positive", "Neutral", "Negative"),
        description="Classifies message tone into Positive, Neutral, or Negative.",
        advisory_note="Advisory staff signal only; never auto-rejects visitors, appointments, or applications.",
    ),
}

TASK_NAMES: tuple[str, ...] = tuple(TASK_SPECS.keys())


def get_task_spec(task: str) -> TaskSpec:
    if task not in TASK_SPECS:
        raise ValueError(f"Unknown ML task: {task!r}")
    return TASK_SPECS[task]


def resolve_data_root(data_root: str | Path | None = None) -> Path:
    if data_root is not None:
        return Path(data_root).resolve()
    raw = current_app.config.get("ML_DATA_ROOT") if has_app_context() else None
    p = Path(raw or "data/ml")
    return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()


def resolve_artefact_root(artefact_root: str | Path | None = None) -> Path:
    if artefact_root is not None:
        resolved = Path(artefact_root).resolve()
    else:
        raw = current_app.config.get("ML_ARTEFACT_ROOT") if has_app_context() else None
        p = Path(raw or "ml_artefacts")
        resolved = p if p.is_absolute() else (PROJECT_ROOT / p).resolve()
    if resolved == STATIC_ROOT or STATIC_ROOT in resolved.parents:
        raise RuntimeError("ML artefacts must never be stored inside app/static/.")
    return resolved
