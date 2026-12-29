"""Stage 8.5 ML training, algorithm comparison, cross-validation, held-out evaluation, and artefact persistence."""
import csv
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import joblib
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    make_scorer,
    precision_score,
    recall_score,
)
from sklearn.model_selection import StratifiedKFold, cross_validate, train_test_split
from sklearn.naive_bayes import MultinomialNB
from sklearn.pipeline import Pipeline
from sklearn.svm import LinearSVC

from app.ml.datasets import DatasetBundle, load_and_validate_dataset
from app.ml.registry import (
    MODEL_VERSION,
    RANDOM_SEED,
    TASK_NAMES,
    get_task_spec,
    resolve_artefact_root,
)

ALGORITHM_NAMES = ("LogisticRegression", "MultinomialNB", "LinearSVC")
DEFAULT_CV_FOLDS = 5
DEFAULT_TEST_SIZE = 0.2


def build_pipeline(algorithm: str) -> Pipeline:
    """Create a fresh scikit-learn Pipeline with TF-IDF strictly inside the pipeline."""
    vectorizer = TfidfVectorizer(
        lowercase=True,
        ngram_range=(1, 2),
        sublinear_tf=True,
        min_df=1,
    )
    if algorithm == "LogisticRegression":
        clf = LogisticRegression(max_iter=1000, random_state=RANDOM_SEED)
    elif algorithm == "MultinomialNB":
        clf = MultinomialNB(alpha=0.5)
    elif algorithm == "LinearSVC":
        clf = LinearSVC(random_state=RANDOM_SEED)
    else:
        raise ValueError(f"Unsupported classifier algorithm: {algorithm!r}")
    return Pipeline([("tfidf", vectorizer), ("clf", clf)])


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class TaskTrainResult:
    task: str
    success: bool
    selected_algorithm: str | None = None
    version: str = MODEL_VERSION
    dataset_size: int = 0
    num_classes: int = 0
    test_accuracy: float | None = None
    test_f1_macro: float | None = None
    model_sha256: str | None = None
    artefact_dir: str | None = None
    error: str | None = None


def _render_model_card(metadata: dict) -> str:
    metrics = metadata["held_out_metrics"]
    lines = [
        f"# Model Card: `{metadata['task']}` ({metadata['version']})",
        "",
        f"- **Task description:** {metadata['description']}",
        f"- **Selected algorithm:** `{metadata['algorithm']}`",
        f"- **Trained at (UTC):** `{metadata['trained_at']}`",
        f"- **Dataset source:** `{metadata['dataset_source']}` (version `{metadata['dataset_version']}`, synthetic={metadata['is_synthetic']})",
        f"- **Dataset size:** {metadata['dataset_size']} unique samples across {len(metadata['class_labels'])} classes",
        f"- **Split:** {metadata['split']['train_size']} train / {metadata['split']['test_size']} held-out test (`stratified={metadata['split']['stratified']}`, `seed={metadata['split']['random_seed']}`)",
        f"- **Cross-validation:** {metadata['cv_method']}",
        f"- **Language coverage:** {', '.join(metadata['language_coverage'])}",
        f"- **Model SHA-256:** `{metadata['sha256']}`",
        "",
        "## Cross-Validation Comparison (Training Split Only)",
        "",
        "| Algorithm | CV Accuracy (mean±std) | CV Macro Precision | CV Macro Recall | CV Macro F1 (mean±std) |",
        "|---|---:|---:|---:|---:|",
    ]
    for alg_name, cv in metadata["cv_comparison"].items():
        lines.append(
            f"| {alg_name} | {cv['accuracy_mean']:.4f} ± {cv['accuracy_std']:.4f} | "
            f"{cv['precision_macro_mean']:.4f} | {cv['recall_macro_mean']:.4f} | "
            f"{cv['f1_macro_mean']:.4f} ± {cv['f1_macro_std']:.4f} |"
        )
    lines.extend(
        [
            "",
            "## Held-Out Test Evaluation",
            "",
            f"- **Accuracy:** {metrics['accuracy']:.4f}",
            f"- **Macro Precision:** {metrics['precision_macro']:.4f}",
            f"- **Macro Recall:** {metrics['recall_macro']:.4f}",
            f"- **Macro F1:** {metrics['f1_macro']:.4f}",
            f"- **Weighted F1:** {metrics['f1_weighted']:.4f}",
            "",
            "## Known Limitations & Safety",
            "",
        ]
    )
    for lim in metadata["limitations"]:
        lines.append(f"- {lim}")
    lines.append("")
    return "\n".join(lines)


def train_and_evaluate_task(
    task: str,
    *,
    data_root: str | Path | None = None,
    artefact_root: str | Path | None = None,
    version: str = MODEL_VERSION,
) -> TaskTrainResult:
    """Train, cross-validate all 3 classifiers, evaluate best on held-out test split, and save artefacts."""
    try:
        spec = get_task_spec(task)
        bundle: DatasetBundle = load_and_validate_dataset(task, data_root=data_root)
        root = resolve_artefact_root(artefact_root)

        X = list(bundle.texts)
        y = list(bundle.labels)
        min_class_count = min(bundle.class_distribution.values())
        num_classes = len(spec.labels)

        # Stratified split whenever each class has enough examples for both sides.
        test_count = max(num_classes, round(len(X) * DEFAULT_TEST_SIZE))
        can_stratify_split = min_class_count >= 2 and test_count >= num_classes and (len(X) - test_count) >= num_classes
        if can_stratify_split:
            X_train, X_test, y_train, y_test = train_test_split(
                X, y, test_size=DEFAULT_TEST_SIZE, random_state=RANDOM_SEED, stratify=y
            )
        else:
            X_train, X_test, y_train, y_test = train_test_split(
                X, y, test_size=DEFAULT_TEST_SIZE, random_state=RANDOM_SEED
            )

        train_min_count = min(
            sum(1 for lbl in y_train if lbl == c) for c in set(y_train)
        )
        n_splits = min(DEFAULT_CV_FOLDS, train_min_count)
        split_limitations: list[str] = []
        if not can_stratify_split:
            split_limitations.append(
                "Dataset too small for stratified hold-out split; unstratified split used."
            )

        cv_results: dict[str, dict[str, float]] = {}
        if n_splits >= 2:
            cv_splitter = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=RANDOM_SEED)
            cv_method = f"{n_splits}-fold StratifiedKFold on training split (macro averaging)"
            scoring = {
                "accuracy": "accuracy",
                "precision_macro": make_scorer(precision_score, average="macro", zero_division=0),
                "recall_macro": make_scorer(recall_score, average="macro", zero_division=0),
                "f1_macro": make_scorer(f1_score, average="macro", zero_division=0),
                "f1_weighted": make_scorer(f1_score, average="weighted", zero_division=0),
            }
            for alg in ALGORITHM_NAMES:
                pipe = build_pipeline(alg)
                scores = cross_validate(
                    pipe, X_train, y_train, cv=cv_splitter, scoring=scoring, error_score="raise"
                )
                cv_results[alg] = {
                    "accuracy_mean": round(float(np.mean(scores["test_accuracy"])), 4),
                    "accuracy_std": round(float(np.std(scores["test_accuracy"])), 4),
                    "precision_macro_mean": round(float(np.mean(scores["test_precision_macro"])), 4),
                    "recall_macro_mean": round(float(np.mean(scores["test_recall_macro"])), 4),
                    "f1_macro_mean": round(float(np.mean(scores["test_f1_macro"])), 4),
                    "f1_macro_std": round(float(np.std(scores["test_f1_macro"])), 4),
                    "f1_weighted_mean": round(float(np.mean(scores["test_f1_weighted"])), 4),
                }
        else:
            cv_method = "Fallback hold-out validation on training split (dataset too small for >=2 CV folds)"
            split_limitations.append(cv_method)
            for alg in ALGORITHM_NAMES:
                pipe = build_pipeline(alg)
                pipe.fit(X_train, y_train)
                preds = pipe.predict(X_train)
                cv_results[alg] = {
                    "accuracy_mean": round(float(accuracy_score(y_train, preds)), 4),
                    "accuracy_std": 0.0,
                    "precision_macro_mean": round(
                        float(precision_score(y_train, preds, average="macro", zero_division=0)), 4
                    ),
                    "recall_macro_mean": round(
                        float(recall_score(y_train, preds, average="macro", zero_division=0)), 4
                    ),
                    "f1_macro_mean": round(
                        float(f1_score(y_train, preds, average="macro", zero_division=0)), 4
                    ),
                    "f1_macro_std": 0.0,
                    "f1_weighted_mean": round(
                        float(f1_score(y_train, preds, average="weighted", zero_division=0)), 4
                    ),
                }

        # Select strictly from cross-validation metrics on the training split (never held-out X_test).
        best_alg = max(
            ALGORITHM_NAMES,
            key=lambda alg: (
                cv_results[alg]["f1_macro_mean"],
                cv_results[alg]["accuracy_mean"],
                -ALGORITHM_NAMES.index(alg),
            ),
        )

        selected_pipeline = build_pipeline(best_alg)
        selected_pipeline.fit(X_train, y_train)

        y_pred = selected_pipeline.predict(X_test)
        class_labels = list(spec.labels)
        cm = confusion_matrix(y_test, y_pred, labels=class_labels).tolist()
        cls_report = classification_report(
            y_test, y_pred, labels=class_labels, output_dict=True, zero_division=0
        )

        held_out_metrics = {
            "averaging": "macro (primary multiclass metric; equal weight per class) and weighted",
            "accuracy": round(float(accuracy_score(y_test, y_pred)), 4),
            "precision_macro": round(
                float(precision_score(y_test, y_pred, average="macro", zero_division=0)), 4
            ),
            "recall_macro": round(
                float(recall_score(y_test, y_pred, average="macro", zero_division=0)), 4
            ),
            "f1_macro": round(
                float(f1_score(y_test, y_pred, average="macro", zero_division=0)), 4
            ),
            "precision_weighted": round(
                float(precision_score(y_test, y_pred, average="weighted", zero_division=0)), 4
            ),
            "recall_weighted": round(
                float(recall_score(y_test, y_pred, average="weighted", zero_division=0)), 4
            ),
            "f1_weighted": round(
                float(f1_score(y_test, y_pred, average="weighted", zero_division=0)), 4
            ),
        }

        version_dir = (root / spec.name / version).resolve()
        if root not in version_dir.parents:
            raise ValueError("Invalid artefact directory path.")
        version_dir.mkdir(parents=True, exist_ok=True)

        model_path = version_dir / "model.joblib"
        joblib.dump(selected_pipeline, model_path)
        model_sha256 = _sha256_file(model_path)

        cm_json_path = version_dir / "confusion_matrix.json"
        cm_json_path.write_text(
            json.dumps({"labels": class_labels, "matrix": cm}, indent=2),
            encoding="utf-8",
        )
        cm_csv_path = version_dir / "confusion_matrix.csv"
        with cm_csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["actual\\predicted", *class_labels])
            for lbl, row_vals in zip(class_labels, cm, strict=True):
                writer.writerow([lbl, *row_vals])

        all_limitations = [*bundle.limitations, *split_limitations]
        metadata = {
            "task": spec.name,
            "display_name": spec.display_name,
            "description": spec.description,
            "advisory_note": spec.advisory_note,
            "algorithm": best_alg,
            "version": version,
            "trained_at": datetime.now(UTC).isoformat(),
            "dataset_source": bundle.source,
            "dataset_version": bundle.dataset_version,
            "is_synthetic": bundle.is_synthetic,
            "dataset_size": len(X),
            "class_labels": class_labels,
            "class_distribution": bundle.class_distribution,
            "split": {
                "train_size": len(X_train),
                "test_size": len(X_test),
                "test_ratio": DEFAULT_TEST_SIZE,
                "stratified": can_stratify_split,
                "random_seed": RANDOM_SEED,
            },
            "cv_method": cv_method,
            "cv_comparison": cv_results,
            "held_out_metrics": held_out_metrics,
            "classification_report": cls_report,
            "confusion_matrix": {"labels": class_labels, "matrix": cm},
            "limitations": all_limitations,
            "language_coverage": list(bundle.language_coverage),
            "sha256": model_sha256,
        }

        meta_path = version_dir / "metadata.json"
        meta_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")

        card_path = version_dir / "model_card.md"
        card_path.write_text(_render_model_card(metadata), encoding="utf-8")

        current_manifest = {
            "task": spec.name,
            "version": version,
            "model_file": f"{version}/model.joblib",
            "metadata_file": f"{version}/metadata.json",
            "confusion_matrix_csv": f"{version}/confusion_matrix.csv",
            "model_sha256": model_sha256,
            "metadata_sha256": _sha256_file(meta_path),
            "updated_at": metadata["trained_at"],
        }
        (root / spec.name / "current.json").write_text(
            json.dumps(current_manifest, indent=2),
            encoding="utf-8",
        )

        return TaskTrainResult(
            task=spec.name,
            success=True,
            selected_algorithm=best_alg,
            version=version,
            dataset_size=len(X),
            num_classes=num_classes,
            test_accuracy=held_out_metrics["accuracy"],
            test_f1_macro=held_out_metrics["f1_macro"],
            model_sha256=model_sha256,
            artefact_dir=str(version_dir),
        )
    except (OSError, ValueError, RuntimeError) as exc:
        return TaskTrainResult(
            task=task,
            success=False,
            version=version,
            error=str(exc),
        )


def train_all_tasks(
    *,
    tasks: tuple[str, ...] | None = None,
    data_root: str | Path | None = None,
    artefact_root: str | Path | None = None,
) -> list[TaskTrainResult]:
    targets = tasks or TASK_NAMES
    return [
        train_and_evaluate_task(task, data_root=data_root, artefact_root=artefact_root)
        for task in targets
    ]
