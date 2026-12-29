# Model Card: `sentiment` (v1)

- **Task description:** Classifies message tone into Positive, Neutral, or Negative.
- **Selected algorithm:** `MultinomialNB`
- **Trained at (UTC):** `2026-12-22T08:38:18.869625+00:00`
- **Dataset source:** `synthetic_hostly_curated_v1` (version `1.0`, synthetic=True)
- **Dataset size:** 120 unique samples across 3 classes
- **Split:** 96 train / 24 held-out test (`stratified=True`, `seed=42`)
- **Cross-validation:** 5-fold StratifiedKFold on training split (macro averaging)
- **Language coverage:** en
- **Model SHA-256:** `f2db56073a9433b6fe519f255e8d6c54ee291f2928e4eefba27b29a007d43c06`

## Cross-Validation Comparison (Training Split Only)

| Algorithm | CV Accuracy (mean±std) | CV Macro Precision | CV Macro Recall | CV Macro F1 (mean±std) |
|---|---:|---:|---:|---:|
| LogisticRegression | 0.6989 ± 0.0713 | 0.7465 | 0.7032 | 0.6915 ± 0.0821 |
| MultinomialNB | 0.7184 ± 0.0437 | 0.7382 | 0.7222 | 0.7185 ± 0.0425 |
| LinearSVC | 0.6884 ± 0.0687 | 0.7191 | 0.6921 | 0.6815 ± 0.0768 |

## Held-Out Test Evaluation

- **Accuracy:** 0.5833
- **Macro Precision:** 0.5866
- **Macro Recall:** 0.5833
- **Macro F1:** 0.5756
- **Weighted F1:** 0.5756

## Known Limitations & Safety

- Curated synthetic English utterances only; advisory signal for staff awareness only.
- Never triggers automatic visitor rejection, appointment cancellation, account blocking, or employment/CV decisions.
- Makes zero psychological or mental-health claims.
