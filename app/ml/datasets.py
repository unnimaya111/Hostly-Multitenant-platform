"""Dataset loading, text normalisation, language checks, and integrity validation for Stage 8.5 ML."""
import csv
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from app.ml.registry import get_task_spec, resolve_data_root

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"\s+")
# Malayalam block U+0D00..U+0D7F and non-ASCII letters (since Stage 8.5 training sets are English-only).
_NON_LATIN_SCRIPT_RE = re.compile(r"[\u0d00-\u0d7f\u0900-\u097f\u0b80-\u0bff\u0600-\u06ff]")


def normalize_text(raw: str | None) -> str:
    """Normalize input text deterministically without touching model vocabularies."""
    if not isinstance(raw, str):
        return ""
    cleaned = _CONTROL_CHARS_RE.sub(" ", raw).strip().lower()
    return _WHITESPACE_RE.sub(" ", cleaned)


def has_unsupported_script(raw: str | None) -> bool:
    """Flag non-English scripts such as Malayalam so the model reports uncertainty cleanly."""
    return bool(raw and _NON_LATIN_SCRIPT_RE.search(raw))


@dataclass(frozen=True)
class DatasetBundle:
    task: str
    texts: tuple[str, ...]
    labels: tuple[str, ...]
    class_distribution: dict[str, int]
    dataset_version: str
    source: str
    is_synthetic: bool
    language_coverage: tuple[str, ...]
    limitations: tuple[str, ...]


def load_and_validate_dataset(
    task: str,
    *,
    data_root: str | Path | None = None,
) -> DatasetBundle:
    """Load and validate CSV records and metadata for one ML task."""
    spec = get_task_spec(task)
    root = resolve_data_root(data_root)
    task_dir = root / spec.name
    csv_path = task_dir / "dataset.csv"
    info_path = task_dir / "dataset_info.json"

    if not csv_path.is_file():
        raise FileNotFoundError(f"Dataset file missing for task {task!r}: {csv_path}")

    info: dict = {}
    if info_path.is_file():
        info = json.loads(info_path.read_text(encoding="utf-8"))

    allowed = set(spec.labels)
    texts: list[str] = []
    labels: list[str] = []
    seen_normalized: set[str] = set()

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "text" not in reader.fieldnames or "label" not in reader.fieldnames:
            raise ValueError(f"Dataset for {task!r} must define 'text' and 'label' CSV headers.")

        for row_num, row in enumerate(reader, start=2):
            norm_text = normalize_text(row.get("text"))
            label = (row.get("label") or "").strip()
            if not norm_text:
                raise ValueError(f"{task} row {row_num}: text cannot be empty.")
            if label not in allowed:
                raise ValueError(f"{task} row {row_num}: invalid label {label!r}.")
            if norm_text in seen_normalized:
                raise ValueError(f"{task} row {row_num}: duplicate normalized example rejected.")
            seen_normalized.add(norm_text)
            texts.append(norm_text)
            labels.append(label)

    if not texts:
        raise ValueError(f"Dataset for {task!r} is empty.")

    counts = Counter(labels)
    missing_classes = [lbl for lbl in spec.labels if counts[lbl] == 0]
    if missing_classes:
        raise ValueError(f"Dataset for {task!r} missing class examples: {missing_classes}")

    if min(counts.values()) < 2:
        raise ValueError(
            f"Dataset for {task!r} requires at least 2 records per class for evaluation."
        )

    return DatasetBundle(
        task=spec.name,
        texts=tuple(texts),
        labels=tuple(labels),
        class_distribution={lbl: int(counts[lbl]) for lbl in spec.labels},
        dataset_version=str(info.get("dataset_version") or "1.0"),
        source=str(info.get("source") or "synthetic_hostly_curated_v1"),
        is_synthetic=bool(info.get("is_synthetic", True)),
        language_coverage=tuple(info.get("language_coverage") or ("en",)),
        limitations=tuple(
            info.get("limitations")
            or ("Curated synthetic English utterances only; not real visitor traffic.",)
        ),
    )
