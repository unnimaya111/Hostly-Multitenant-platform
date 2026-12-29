# Model Card: `visitor_intent` (v1)

- **Task description:** Classifies visitor and public assistant messages into 10 Hostly intent classes.
- **Selected algorithm:** `LogisticRegression`
- **Trained at (UTC):** `2026-12-22T08:38:17.912195+00:00`
- **Dataset source:** `synthetic_hostly_curated_v1` (version `1.0`, synthetic=True)
- **Dataset size:** 160 unique samples across 10 classes
- **Split:** 128 train / 32 held-out test (`stratified=True`, `seed=42`)
- **Cross-validation:** 5-fold StratifiedKFold on training split (macro averaging)
- **Language coverage:** en
- **Model SHA-256:** `4558192f6df61b4a4944b8f149be04ceee35e0ffd0117701c4498014e9873059`

## Cross-Validation Comparison (Training Split Only)

| Algorithm | CV Accuracy (mean±std) | CV Macro Precision | CV Macro Recall | CV Macro F1 (mean±std) |
|---|---:|---:|---:|---:|
| LogisticRegression | 0.4865 ± 0.1373 | 0.5210 | 0.5100 | 0.4803 ± 0.1154 |
| MultinomialNB | 0.4237 ± 0.1208 | 0.4617 | 0.4433 | 0.4195 ± 0.1125 |
| LinearSVC | 0.4782 ± 0.1073 | 0.4954 | 0.4900 | 0.4623 ± 0.0868 |

## Held-Out Test Evaluation

- **Accuracy:** 0.7188
- **Macro Precision:** 0.7733
- **Macro Recall:** 0.7333
- **Macro F1:** 0.7155
- **Weighted F1:** 0.7067

## Known Limitations & Safety

- Curated synthetic English utterances only; not production traffic.
- Malayalam and Manglish phrasing are not covered and must trigger uncertainty.
- Predictions are advisory only and never authorise or execute appointment actions.
