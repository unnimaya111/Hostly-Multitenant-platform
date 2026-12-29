# Hostly Stage 8.5 ML Datasets

## Origin & Authenticity Statement
- **Dataset type:** Manually curated **synthetic** English datasets created specifically for Hostly's four Stage 8.5 NLP classification tasks (`synthetic_hostly_curated_v1`).
- **Not production visitor logs:** None of these examples come from real customer interactions, production company databases, or private CV files. No applicant resumes, CVs, emails, phone numbers, or personal data are included.
- **Zero duplicate inflation:** Every dataset loader verifies non-empty rows, closed valid labels, and zero duplicate normalized samples before splitting or training.

## Tasks & Class Inventories
| Task | Classes | Total Samples | Split (80/20 Stratified) | CV Method |
|---|---:|---:|---:|---|
| `visitor_intent` | 10 (`appointment_enquiry`, `appointment_availability`, `appointment_request`, `appointment_rescheduling`, `appointment_cancellation`, `company_information`, `department_enquiry`, `recruitment_enquiry`, `reception_check_in`, `general_enquiry`) | 160 (16/class) | 128 train / 32 test | 5-fold StratifiedKFold |
| `department_category` | 5 (`HR`, `Finance`, `IT`, `Administration`, `General`) | 120 (24/class) | 96 train / 24 test | 5-fold StratifiedKFold |
| `faq_category` | 8 (`Appointments`, `Company information`, `Departments`, `Working hours`, `Recruitment`, `Reception`, `Visitor guidance`, `General information`) | 144 (18/class) | 115 train / 29 test | 5-fold StratifiedKFold |
| `sentiment` | 3 (`Positive`, `Neutral`, `Negative`) | 120 (40/class) | 96 train / 24 test | 5-fold StratifiedKFold |

## Preparation Method
1. Sentences were authored directly around Hostly multi-tenant visitor workflows (slot checks, booking, rescheduling, cancellation, company/department discovery, working hours, reception check-in/walk-ins, job/CV guidance, and visitor feedback tone).
2. Texts undergo lightweight normalization (`normalize_text`) at training and inference time without touching `TfidfVectorizer` prior to cross-validation or train/test splitting.

## Language Coverage & Known Limitations
- **Language coverage:** English only (`en`).
- **Malayalam / Manglish:** Not represented in labelled training sets; Hostly explicitly flags non-Latin/Malayalam Unicode text (`\u0d00-\u0d7f`) or out-of-vocabulary Manglish tokens as uncertain (`uncertain=True`) rather than fabricating confident predictions.
- **Evaluation disclaimer:** Held-out metrics reflect generalization across held-out synthetic splits under controlled domain phrasing, not real-world accuracy benchmarks on unseen visitor traffic.
- **Advisory boundary:** All four ML outputs are strictly advisory signals and never authorise database actions, bypass appointment confirmation cards, alter recruitment/application state, or leak restricted tenant data.
