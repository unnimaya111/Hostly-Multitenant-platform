# Model Card: `faq_category` (v1)

- **Task description:** Categorises questions into 8 Hostly FAQ domains alongside retrieval.
- **Selected algorithm:** `LinearSVC`
- **Trained at (UTC):** `2026-12-22T08:38:18.563029+00:00`
- **Dataset source:** `synthetic_hostly_curated_v1` (version `1.0`, synthetic=True)
- **Dataset size:** 144 unique samples across 8 classes
- **Split:** 115 train / 29 held-out test (`stratified=True`, `seed=42`)
- **Cross-validation:** 5-fold StratifiedKFold on training split (macro averaging)
- **Language coverage:** en
- **Model SHA-256:** `e0a6a89220849b3d56556770db116582a39610c30098af221f88518240bdd621`

## Cross-Validation Comparison (Training Split Only)

| Algorithm | CV Accuracy (mean±std) | CV Macro Precision | CV Macro Recall | CV Macro F1 (mean±std) |
|---|---:|---:|---:|---:|
| LogisticRegression | 0.5043 ± 0.0806 | 0.5504 | 0.5000 | 0.4896 ± 0.0778 |
| MultinomialNB | 0.4870 ± 0.0748 | 0.5268 | 0.4792 | 0.4629 ± 0.0824 |
| LinearSVC | 0.5739 ± 0.0748 | 0.5986 | 0.5667 | 0.5571 ± 0.0904 |

## Held-Out Test Evaluation

- **Accuracy:** 0.5862
- **Macro Precision:** 0.5938
- **Macro Recall:** 0.5625
- **Macro F1:** 0.5568
- **Weighted F1:** 0.5777

## Known Limitations & Safety

- Curated synthetic English FAQ prompts only.
- Advisory categorization never relaxes tenant isolation, visibility rules, or audience permissions.
