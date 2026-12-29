"""Hostly Stage 8.5 reproducible NLP classification package (scikit-learn + TF-IDF)."""
from app.ml.datasets import has_unsupported_script, load_and_validate_dataset, normalize_text
from app.ml.inference import (
    clear_model_cache,
    get_all_task_reports,
    inspect_task_model,
    map_category_to_company_department,
    predict_department_category,
    predict_faq_category,
    predict_sentiment,
    predict_task,
    predict_visitor_intent,
)
from app.ml.registry import MODEL_VERSION, TASK_NAMES, TASK_SPECS, get_task_spec
from app.ml.training import train_all_tasks, train_and_evaluate_task

__all__ = [
    "MODEL_VERSION",
    "TASK_NAMES",
    "TASK_SPECS",
    "clear_model_cache",
    "get_all_task_reports",
    "get_task_spec",
    "has_unsupported_script",
    "inspect_task_model",
    "load_and_validate_dataset",
    "map_category_to_company_department",
    "normalize_text",
    "predict_department_category",
    "predict_faq_category",
    "predict_sentiment",
    "predict_task",
    "predict_visitor_intent",
    "train_all_tasks",
    "train_and_evaluate_task",
]
