# Model Card: `department_category` (v1)

- **Task description:** Maps visitor inquiry text to a generic department category for tenant-scoped lookup.
- **Selected algorithm:** `MultinomialNB`
- **Trained at (UTC):** `2026-12-22T08:38:18.268072+00:00`
- **Dataset source:** `synthetic_hostly_curated_v1` (version `1.0`, synthetic=True)
- **Dataset size:** 120 unique samples across 5 classes
- **Split:** 96 train / 24 held-out test (`stratified=True`, `seed=42`)
- **Cross-validation:** 5-fold StratifiedKFold on training split (macro averaging)
- **Language coverage:** en
- **Model SHA-256:** `8d1462fca21e3f3a228ef5495da3253cf0fea7ad434dfd682f51c0b2851f09c8`

## Cross-Validation Comparison (Training Split Only)

| Algorithm | CV Accuracy (mean±std) | CV Macro Precision | CV Macro Recall | CV Macro F1 (mean±std) |
|---|---:|---:|---:|---:|
| LogisticRegression | 0.5537 ± 0.1139 | 0.5347 | 0.5567 | 0.5177 ± 0.1208 |
| MultinomialNB | 0.5842 ± 0.0887 | 0.5637 | 0.5867 | 0.5482 ± 0.0889 |
| LinearSVC | 0.5537 ± 0.1037 | 0.5410 | 0.5567 | 0.5198 ± 0.1175 |

## Held-Out Test Evaluation

- **Accuracy:** 0.7083
- **Macro Precision:** 0.7000
- **Macro Recall:** 0.7000
- **Macro F1:** 0.6939
- **Weighted F1:** 0.7020

## Known Limitations & Safety

- Curated synthetic English text; does not include tenant-private directory records.
- Maps generic categories to a company's active DB departments only with server-side tenant checks and safe General fallback.
