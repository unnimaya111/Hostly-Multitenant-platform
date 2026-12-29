"""Verified Stage 8.5 ML model loading, SHA-256 checksum checks, caching, and advisory inference."""
import hashlib
import json
import math
import secrets
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import joblib
from sqlalchemy import select

from app.extensions import db
from app.ml.datasets import has_unsupported_script, normalize_text
from app.ml.registry import (
    TASK_NAMES,
    TaskSpec,
    get_task_spec,
    resolve_artefact_root,
)
from app.models.directory import Department
from app.security.tenancy import tenant_context

# Cached verified pipelines: key -> (pipeline, metadata)
_MODEL_CACHE: dict[tuple[str, str, str, str], tuple[object, dict]] = {}

# Map generic ML department categories -> matching candidate names in Hostly companies.
_DEPARTMENT_CATEGORY_CANDIDATES: dict[str, tuple[str, ...]] = {
    "HR": ("Human Resources", "HR", "People", "Talent"),
    "Finance": ("Finance", "Accounting", "Accounts", "Billing", "Procurement"),
    "IT": ("IT & Security", "IT", "Information Technology", "Engineering", "Security"),
    "Administration": ("Administration", "Admin", "Operations", "Facilities", "Front Office"),
    "General": ("General", "Customer Support", "Reception", "Administration"),
}


def clear_model_cache() -> None:
    """Clear in-process pipeline cache (used after explicit CLI training or in tests)."""
    _MODEL_CACHE.clear()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class LoadedModelState:
    task: str
    status: str  # "ready" | "not_trained" | "unavailable" | "checksum_failed"
    spec: TaskSpec
    pipeline: object | None = None
    metadata: dict | None = None
    confusion_matrix_csv_path: Path | None = None
    reason: str | None = None


@dataclass(frozen=True)
class PredictionResult:
    task: str
    status: str  # "ok" | "uncertain" | "not_trained" | "unavailable" | "checksum_failed" | "invalid_input"
    label: str | None
    confidence: float | None
    uncertain: bool
    model_version: str | None = None
    algorithm: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "task": self.task,
            "status": self.status,
            "label": self.label,
            "confidence": self.confidence,
            "uncertain": self.uncertain,
            "model_version": self.model_version,
            "algorithm": self.algorithm,
            "reason": self.reason,
        }


def _safe_subpath(root: Path, rel_path: str | None) -> Path | None:
    if not rel_path or not isinstance(rel_path, str):
        return None
    candidate = (root / rel_path).resolve()
    if root not in candidate.parents:
        return None
    return candidate


def inspect_task_model(
    task: str,
    *,
    artefact_root: str | Path | None = None,
    load_pipeline: bool = False,
) -> LoadedModelState:
    """Inspect model files and verify SHA-256 integrity before any joblib deserialization."""
    spec = get_task_spec(task)
    try:
        root = resolve_artefact_root(artefact_root)
    except RuntimeError as exc:
        return LoadedModelState(task=task, status="unavailable", spec=spec, reason=str(exc))

    task_dir = (root / spec.name).resolve()
    if root not in task_dir.parents:
        return LoadedModelState(
            task=task, status="unavailable", spec=spec, reason="Invalid artefact directory."
        )

    manifest_path = task_dir / "current.json"
    if not manifest_path.is_file():
        return LoadedModelState(
            task=task,
            status="not_trained",
            spec=spec,
            reason="No trained model manifest exists for this task yet.",
        )

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return LoadedModelState(
            task=task, status="unavailable", spec=spec, reason="Model manifest is unreadable."
        )

    model_path = _safe_subpath(task_dir, manifest.get("model_file"))
    meta_path = _safe_subpath(task_dir, manifest.get("metadata_file"))
    cm_csv_path = _safe_subpath(task_dir, manifest.get("confusion_matrix_csv"))
    expected_model_sha = str(manifest.get("model_sha256") or "")
    expected_meta_sha = str(manifest.get("metadata_sha256") or "")
    version = str(manifest.get("version") or "")

    if model_path is None or meta_path is None or not model_path.is_file() or not meta_path.is_file():
        return LoadedModelState(
            task=task,
            status="unavailable",
            spec=spec,
            reason="Model artefact or metadata file is missing.",
        )

    actual_meta_sha = _sha256_file(meta_path)
    if not expected_meta_sha or not secrets.compare_digest(actual_meta_sha, expected_meta_sha):
        return LoadedModelState(
            task=task,
            status="checksum_failed",
            spec=spec,
            reason="Metadata SHA-256 verification failed.",
        )

    try:
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return LoadedModelState(
            task=task, status="unavailable", spec=spec, reason="Model metadata is unreadable."
        )

    meta_sha = str(metadata.get("sha256") or "")
    actual_model_sha = _sha256_file(model_path)
    if (
        not expected_model_sha
        or not meta_sha
        or not secrets.compare_digest(actual_model_sha, expected_model_sha)
        or not secrets.compare_digest(actual_model_sha, meta_sha)
    ):
        return LoadedModelState(
            task=task,
            status="checksum_failed",
            spec=spec,
            metadata=metadata,
            reason="Model artefact SHA-256 verification failed; artefact rejected.",
        )

    if metadata.get("task") != spec.name or metadata.get("version") != version:
        return LoadedModelState(
            task=task,
            status="checksum_failed",
            spec=spec,
            metadata=metadata,
            reason="Model metadata does not match registered task or version.",
        )

    if not load_pipeline:
        return LoadedModelState(
            task=task,
            status="ready",
            spec=spec,
            metadata=metadata,
            confusion_matrix_csv_path=cm_csv_path if cm_csv_path and cm_csv_path.is_file() else None,
        )

    cache_key = (str(root), spec.name, version, actual_model_sha)
    cached = _MODEL_CACHE.get(cache_key)
    if cached is not None:
        pipe, cached_meta = cached
        return LoadedModelState(
            task=task,
            status="ready",
            spec=spec,
            pipeline=pipe,
            metadata=cached_meta,
            confusion_matrix_csv_path=cm_csv_path if cm_csv_path and cm_csv_path.is_file() else None,
        )

    try:
        pipe = joblib.load(model_path)
    except (OSError, ValueError, EOFError, TypeError, AttributeError):
        return LoadedModelState(
            task=task,
            status="unavailable",
            spec=spec,
            metadata=metadata,
            reason="Model artefact could not be deserialised.",
        )

    _MODEL_CACHE[cache_key] = (pipe, metadata)
    return LoadedModelState(
        task=task,
        status="ready",
        spec=spec,
        pipeline=pipe,
        metadata=metadata,
        confusion_matrix_csv_path=cm_csv_path if cm_csv_path and cm_csv_path.is_file() else None,
    )


def _score_vector(pipeline, norm_text: str, classes: list[str]) -> tuple[str, float]:
    if hasattr(pipeline, "predict_proba"):
        probs = pipeline.predict_proba([norm_text])[0]
        best_idx = int(max(range(len(classes)), key=lambda i: float(probs[i])))
        return str(classes[best_idx]), round(float(probs[best_idx]), 4)

    if hasattr(pipeline, "decision_function"):
        raw_scores = pipeline.decision_function([norm_text])
        if hasattr(raw_scores[0], "__len__"):
            vec = [float(v) for v in raw_scores[0]]
        else:
            score = float(raw_scores[0])
            vec = [-score, score]
        max_s = max(vec)
        exps = [math.exp(v - max_s) for v in vec]
        denom = sum(exps) or 1.0
        probs = [e / denom for e in exps]
        best_idx = int(max(range(len(classes)), key=lambda i: probs[i]))
        return str(classes[best_idx]), round(float(probs[best_idx]), 4)

    pred = str(pipeline.predict([norm_text])[0])
    return pred, 1.0 / max(1, len(classes))


def predict_task(
    task: str,
    raw_text: str | None,
    *,
    artefact_root: str | Path | None = None,
) -> PredictionResult:
    """Run verified cached inference on normalized input text without ever training inline."""
    if not isinstance(raw_text, str):
        return PredictionResult(
            task=task,
            status="invalid_input",
            label=None,
            confidence=None,
            uncertain=True,
            reason="Input text must be a string.",
        )

    if has_unsupported_script(raw_text):
        state = inspect_task_model(task, artefact_root=artefact_root, load_pipeline=False)
        meta = state.metadata or {}
        return PredictionResult(
            task=task,
            status="uncertain",
            label=None,
            confidence=0.0,
            uncertain=True,
            model_version=meta.get("version"),
            algorithm=meta.get("algorithm"),
            reason="Unsupported language or script; English-only models report uncertainty safely.",
        )

    from app.ai.multilingual import is_manglish_text

    if is_manglish_text(raw_text):
        state = inspect_task_model(task, artefact_root=artefact_root, load_pipeline=False)
        meta = state.metadata or {}
        return PredictionResult(
            task=task,
            status="uncertain",
            label=None,
            confidence=0.0,
            uncertain=True,
            model_version=meta.get("version"),
            algorithm=meta.get("algorithm"),
            reason="Manglish input detected; Stage 8.5 ML classifiers are English-only.",
        )

    norm = normalize_text(raw_text)
    if not norm:
        return PredictionResult(
            task=task,
            status="invalid_input",
            label=None,
            confidence=None,
            uncertain=True,
            reason="Empty input text.",
        )

    state = inspect_task_model(task, artefact_root=artefact_root, load_pipeline=True)
    if state.status != "ready" or state.pipeline is None or state.metadata is None:
        return PredictionResult(
            task=task,
            status=state.status,
            label=None,
            confidence=None,
            uncertain=True,
            model_version=(state.metadata or {}).get("version"),
            algorithm=(state.metadata or {}).get("algorithm"),
            reason=state.reason or "Model unavailable.",
        )

    pipe = state.pipeline
    meta = state.metadata
    classes = list(getattr(pipe, "classes_", meta.get("class_labels") or []))
    tfidf = pipe.named_steps.get("tfidf") if hasattr(pipe, "named_steps") else None
    if tfidf is not None:
        transformed = tfidf.transform([norm])
        if transformed.nnz == 0:
            return PredictionResult(
                task=task,
                status="uncertain",
                label=None,
                confidence=0.0,
                uncertain=True,
                model_version=meta.get("version"),
                algorithm=meta.get("algorithm"),
                reason="Input contains no known vocabulary terms from training data.",
            )

    label, confidence = _score_vector(pipe, norm, classes)
    num_classes = max(1, len(classes))
    min_confidence = max(0.20, min(0.42, 1.6 / num_classes))
    if confidence < min_confidence:
        return PredictionResult(
            task=task,
            status="uncertain",
            label=label,
            confidence=confidence,
            uncertain=True,
            model_version=meta.get("version"),
            algorithm=meta.get("algorithm"),
            reason="Confidence is below the uncertainty threshold.",
        )

    return PredictionResult(
        task=task,
        status="ok",
        label=label,
        confidence=confidence,
        uncertain=False,
        model_version=meta.get("version"),
        algorithm=meta.get("algorithm"),
    )


def predict_visitor_intent(text: str | None, *, artefact_root: str | Path | None = None) -> PredictionResult:
    return predict_task("visitor_intent", text, artefact_root=artefact_root)


def predict_department_category(text: str | None, *, artefact_root: str | Path | None = None) -> PredictionResult:
    return predict_task("department_category", text, artefact_root=artefact_root)


def predict_faq_category(text: str | None, *, artefact_root: str | Path | None = None) -> PredictionResult:
    return predict_task("faq_category", text, artefact_root=artefact_root)


def predict_sentiment(text: str | None, *, artefact_root: str | Path | None = None) -> PredictionResult:
    return predict_task("sentiment", text, artefact_root=artefact_root)


def map_category_to_company_department(
    company_id: UUID | None,
    raw_text: str | None,
    *,
    artefact_root: str | Path | None = None,
) -> dict[str, object]:
    """Suggest an active department belonging strictly to `company_id`, falling back to General."""
    pred = predict_department_category(raw_text, artefact_root=artefact_root)
    suggested_category = pred.label if (pred.status == "ok" and pred.label) else "General"

    if company_id is None:
        return {
            **pred.to_dict(),
            "suggested_category": suggested_category,
            "department_id": None,
            "department_name": "General",
            "fallback": True,
        }

    with tenant_context(company_id):
        active_depts = list(
            db.session.scalars(
                select(Department)
                .where(Department.company_id == company_id, Department.is_active.is_(True))
                .order_by(Department.name.asc())
            ).all()
        )

    candidates = _DEPARTMENT_CATEGORY_CANDIDATES.get(suggested_category, ("General",))
    matched_dept: Department | None = None
    for cand in candidates:
        cand_low = cand.lower()
        exact = next((d for d in active_depts if d.name.lower() == cand_low), None)
        if exact is not None:
            matched_dept = exact
            break
        partial = next((d for d in active_depts if cand_low in d.name.lower()), None)
        if partial is not None:
            matched_dept = partial
            break

    if matched_dept is None:
        return {
            **pred.to_dict(),
            "suggested_category": suggested_category,
            "department_id": None,
            "department_name": "General",
            "fallback": True,
        }

    return {
        **pred.to_dict(),
        "suggested_category": suggested_category,
        "department_id": str(matched_dept.id),
        "department_name": matched_dept.name,
        "fallback": False,
    }


def get_all_task_reports(*, artefact_root: str | Path | None = None) -> list[dict[str, object]]:
    """Build verified status & evaluation summaries for Platform Manager Assistant Models view."""
    reports: list[dict[str, object]] = []
    for task in TASK_NAMES:
        state = inspect_task_model(task, artefact_root=artefact_root, load_pipeline=False)
        meta = state.metadata or {}
        metrics = meta.get("held_out_metrics") or {}
        status_label = {
            "ready": "Trained & verified",
            "not_trained": "Not trained",
            "unavailable": "Unavailable",
            "checksum_failed": "Integrity warning",
        }[state.status]
        reports.append(
            {
                "task": task,
                "display_name": state.spec.display_name,
                "description": state.spec.description,
                "advisory_note": state.spec.advisory_note,
                "status": state.status,
                "status_label": status_label,
                "available": state.status == "ready",
                "reason": state.reason,
                "algorithm": meta.get("algorithm"),
                "version": meta.get("version"),
                "dataset_source": meta.get("dataset_source"),
                "dataset_type": (
                    "Synthetic (curated)"
                    if meta.get("is_synthetic", True) and meta
                    else meta.get("dataset_source")
                ),
                "dataset_size": meta.get("dataset_size"),
                "num_classes": len(meta.get("class_labels") or state.spec.labels),
                "class_labels": meta.get("class_labels") or list(state.spec.labels),
                "class_distribution": meta.get("class_distribution") or {},
                "trained_at": meta.get("trained_at"),
                "accuracy": metrics.get("accuracy"),
                "precision": metrics.get("precision_macro"),
                "recall": metrics.get("recall_macro"),
                "f1_score": metrics.get("f1_macro"),
                "f1_weighted": metrics.get("f1_weighted"),
                "cv_method": meta.get("cv_method"),
                "cv_comparison": meta.get("cv_comparison") or {},
                "classification_report": meta.get("classification_report") or {},
                "confusion_matrix": meta.get("confusion_matrix"),
                "has_confusion_csv": state.confusion_matrix_csv_path is not None,
                "limitations": meta.get("limitations") or [],
                "language_coverage": meta.get("language_coverage") or ["en"],
                "sha256": meta.get("sha256"),
            }
        )
    return reports
