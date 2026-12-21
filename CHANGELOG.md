# Changelog

All notable changes to Hostly are recorded by stage.

## Stage 8.2 — Gemini AI Integration & Atomic ₹500 Monthly Ceiling

- **Google Gemini Adapter (`app/ai/gemini_provider.py`, `app/ai/gateway.py`, `requirements.txt`):**
  - Integrated the official `google-genai>=1.0,<2` SDK via `GeminiAIProvider`, preserving the unified `AIProvider` gateway and offline `FakeAIProvider`.
  - Targeted verified model `gemini-3.5-flash-lite` (standard Gemini Developer API pricing: `$0.30` / 1M input tokens, `$2.50` / 1M output tokens including thinking tokens; source `https://ai.google.dev/gemini-api/docs/pricing`, verified 2026-12-21), with verified pricing entries also supporting `gemini-3.1-flash-lite` (`$0.25`/`$1.50`) and `gemini-2.5-flash-lite` (`$0.10`/`$0.40`). Rejects unknown models/pricing safely.
  - Separated `system_instruction` strictly from untrusted retrieved knowledge data and conversation turns; added configurable request timeouts (`GEMINI_TIMEOUT_SECONDS`), response sanitization/bounds, API-key reflection blocking, and safe `disabled` / `unavailable` / `provider_error` states without silent fake-response fallback.
- **Safe Configuration & Atomic ₹500 Hard Ceiling (`app/config.py`, `.env.example`, `app/ai/service.py`):**
  - Kept live Gemini disabled by default (`ASSISTANT_PROVIDER=fake`, `GEMINI_LIVE_ENABLED=false`); `TestingConfig` pins fake-only execution. `GEMINI_API_KEY` is read privately from `.env`.
  - Enforced conservative USD->INR conversion (`ASSISTANT_USD_TO_INR=95.0`) plus a 25% safety buffer (`ASSISTANT_COST_SAFETY_MARGIN=1.25`) using atomic pre-call `SELECT ... FOR UPDATE` reservations (`reserve_usage_and_budget`) and post-call reconciliation/release (`_reconcile_month_budget`) on `assistant_usage` without schema changes. Missing/invalid `usage_metadata` retains the full conservative reservation.
  - Preserved all Stage 8.1 rate limits (`20`/hr/user, `100`/day/user, `1000`/day/company), forced RLS, visibility filtering, CV exclusion, and stateless public chats.
- **Verification Scope (`tests/unit/test_stage8_2_gemini.py`):**
  - Tested via `FakeAIProvider` and mocked `google-genai` SDK clients only; **real live Gemini API connection has not yet been live-tested**.

## Stage 8.1 — Unified AI Assistant Foundation (Gateway, Retrieval & Rate Limits)

- Added additive Alembic migration `65a91b7e6ea6` (`stage8_1_assistant_foundation`, chained after `106e6d51009b`; left unapplied on `hostly` until manual backup and review):
  - Added `company_knowledge_items` (`public`, `visitor`, `staff_only` visibilities, active toggle, generated PostgreSQL `TSVECTOR` + GIN index `ix_company_knowledge_search`, composite FK to `staff_users`, and forced RLS isolating knowledge rows strictly to `app.company_id`).
  - Added `assistant_conversations` (`visitor` 30-day / `staff` 90-day / `platform` 90-day retention windows; public website & public company scopes strictly rejected at DB CHECK level) and `assistant_messages` with owner-scoped forced RLS (`app.visitor_id`, `app.staff_user_id` + `app.company_id`, `app.is_platform`).
  - Added `assistant_usage` for cross-worker atomic PostgreSQL rate limiting (`20/hr/user`, `100/day/user`, `1000/day/company`) and `₹500` monthly budget tracking (`assistant_usage_context()`).
- **Gateway, Context Resolver, Guardrails & Retrieval (`app/ai/*`, `app/config.py`, `app/security/tenancy.py`, `app/security/permissions.py`):**
  - Implemented provider-independent `AIProvider` gateway (`app/ai/gateway.py`) and deterministic offline `FakeAIProvider` (`app/ai/fake_provider.py`) with safe fallback when live Gemini (`Stage 8.2`) is not configured.
  - Added verified session + URL context resolver (`app/ai/context.py`) with signed `conversation_token` binding and static versioned Hostly guides (`app/ai/docs.py`).
  - Implemented pre-retrieval prompt-injection, CV-exclusion, cross-tenant, and role refusal checks plus visibility-filtered PostgreSQL full-text search (`app/ai/retrieval.py`), atomic PostgreSQL `SELECT ... FOR UPDATE` usage/budget limits (`app/ai/service.py`), and metadata-only audit logging.
- **Scope-Matched Endpoints, Knowledge CRUD & CSP-Safe UI (`app/web/*`, `app/__init__.py`, `app/templates/*`, `app/static/js/assistant.js`, `app/static/css/components.css`):**
  - Preserved strict cookie paths (`/platform`, `/c`, `/`) by wiring thin scope-matched assistant endpoints (`public.assistant_message`, `public.company_assistant_message`, `visitor.assistant_message`, `visitor.company_assistant_message`, `company.assistant_message`, `platform.assistant_message`) plus Company Admin `/c/<slug>/app/knowledge` management.
  - Added CSP-compliant Lagoon/plum floating Ask Hostly launcher & accessible drawer UI (`_assistant_panel.html`, external `assistant.js` with safe `textContent` rendering, and light/dark mode styles).

## Stage 6 — Reception Desk, Appointment Check-In, Walk-Ins & Visit Management

- Preserved applied migration `e4f8a2b91c30` (`stage6_qr_passes_and_visits`) and added reversible cleanup migration `f8a1c3d72b90` (`stage6b_drop_visitor_passes`, chained after `e4f8a2b91c30`; left unapplied on `hostly` until manual backup and review) to drop unused `visitor_passes` while retaining `visits`:
  - Retained `visits` (appointment-backed and independent walk-in visits, `checked_in`/`meeting_started`/`checked_out` statuses, staff & timestamp tracking, composite tenant FKs, walk-in unlinked constraint `visit_type <> 'walk_in' OR (appointment_id IS NULL AND visitor_id IS NULL)`, partial unique indexes `uq_visits_open_visitor_company` and `uq_visits_open_appointment`) with PostgreSQL forced RLS isolating reads to `app.company_id` or owning `app.visitor_id` (excluding walk-ins where `visitor_id IS NULL`), restricting writes strictly to `app.company_id`, and preserving D2 exclusion of `platform_context()`.
- **QR/Pass Scope Removal (`app/config.py`, `app/models/visits.py`, `requirements.txt`):**
  - Removed `VisitorPass`, `app/services/passes.py`, `PASS_SIGNING_KEY`, `segno==1.6.6`, `/visitor/appointments/<id>/pass.svg`, `/c/<slug>/app/appointments/<id>/reissue-pass`, camera scanner JS, and QR/pass templates/audit events (`pass.*`).
- **Visitor Arrival Information & Reception Desk (`app/services/visits.py`, `app/web/visitor.py`, `app/web/company_portal.py`, `app/templates/visitor/*`, `app/templates/company/*`, `app/templates/public/*`):**
  - Replaced QR pass panels on Visitor Dashboard and Appointment Detail with **Arrival Information** cards showing the `APT-` reference, scheduled date & time, status, reception instructions, and visit progress.
  - Implemented receptionist-only `/c/<slug>/app/desk` (`APT-` appointment reference lookup, atomic `SELECT ... FOR UPDATE` appointment check-in, independent walk-ins with `visitor_id=NULL`, `start-meeting` and `check-out` transitions completing appointments and recording `AppointmentHistory`) and `/c/<slug>/app/visits` history with Company Admin read-only oversight (403 on operational desk routes) and `visit.*` audit events.
  - Updated public marketing pages (`home.html`, `features.html`, `how_it_works.html`, `spot-pass.svg`) from QR passes to appointment reference check-in.
- **Stage 6 Verification (`tests/unit/test_stage6_desk_and_visits.py`, `tests/unit/test_homepage.py`, `tests/conftest.py`):**
  - Verified QR/pass removal, `Arrival Information` cards, receptionist desk & role/tenant isolation, independent walk-ins, audit logs, forced RLS / D2 / composite FKs / partial unique indexes, and genuine multi-threaded PostgreSQL `threading.Barrier(2)` appointment check-in concurrency.

## Stage 5 — Department Appointments, Receptionist Decisions, Weekly Schedule & Visitor Notifications

- Added additive Alembic migration `c2e7b4d91a10` (`stage5_appointments_and_visitor_notifications`, chained after `a1c4e8b92f03`; left unapplied on `hostly` until manual backup and review):
  - Added `appointments` (department-based via composite `(company_id, department_id)` FK, `Pending`/`Approved`/`Rejected`/`Reschedule Requested`/`Cancelled`/`Not Attended`/`Completed` statuses, company-local date/times + UTC timestamps, `expires_at` pending window), append-only `appointment_history` (enforced by `forbid_change()` trigger), and `visitor_notifications` (in-app visitor notification inbox).
  - Enforced PostgreSQL forced RLS policies isolating company appointments to `app.company_id` or owning `app.visitor_id` (`app.security.tenancy.visitor_context`), restricting notification reads/updates strictly to `app.visitor_id`, and preserving D2 exclusion of `platform_context()`.
- **Appointment Scheduling, Capacity & Expiry (`app/services/appointments.py`, `app/cli.py`):**
  - Implemented `Company.timezone`-aware available slot calculation respecting `CompanyHour` open windows, `CompanyHoliday` exclusions, past times, and row-locked `Department.slot_capacity` (`with_for_update()`, D5).
  - Implemented `create_appointment`, `reschedule_by_visitor`, `cancel_by_visitor`, Receptionist `approve_appointment`, `reject_appointment` (mandatory reason), `request_reschedule` (mandatory reason), `mark_not_attended` (`Not Attended` separate from `Cancelled`), and idempotent `expire_pending_appointments()` + `flask expire-appointments` CLI command (`Cancelled (expired)`).
- **Visitor & Company Portal Appointment UIs (`app/web/visitor.py`, `app/web/company_portal.py`, `app/templates/visitor/*`, `app/templates/company/*`, `app/static/js/app.js`, `app/static/css/components.css`):**
  - Upgraded `/visitor/` dashboard with `.area-v` terracotta sidebar accent, single non-duplicated `Next visit` / `Your visitor account` / `Your visitor pass` Stage 6 readiness cards, featured upcoming appointment card (`Reschedule` / `Cancel`), accessible `Notifications` (unread count, mark read / mark all read), `Appointments`, and `Visit history` tabs, plus progressive-enhancement 3-step `#s-v-book` wizard & JSON slot fetching on `/visitor/companies/<slug>` and `/visitor/appointments/<id>/reschedule`.
  - Added shared `/c/<slug>/app/appointments` (`List` with selected-row highlight & `Week` 7-day grid + master-detail Approve/Reject/Reschedule/Not Attended controls) and `/c/<slug>/app/appointments/<id>` for Receptionists, Receptionist `/app/today` attention/today panels, and strictly read-only Appointments overview card & oversight views (403 on all decision routes) for Company Admin.

## Stage 4 — Global Visitor Accounts, Authentication & Dashboard

- Added additive Alembic migration `a1c4e8b92f03` (`stage4_global_visitor_accounts`, chained after `f6ff5c26f188`; left unapplied on `hostly` until manual backup and review):
  - Added global `visitors` table (Decision D1) with `email` (case-insensitive unique index `uq_visitors_email`), `full_name`, optional `phone`, `scrypt` `password_hash`, `status` (`active` / `disabled`), lockout counters (`failed_attempts`, `locked_until`), `last_login_at`, and named non-blank/status `CHECK` constraints.
- **Global Visitor Service, Auth & Isolation (`app/models/accounts.py`, `app/security/auth.py`, `app/security/permissions.py`, `app/services/visitors.py`, `app/services/staff_accounts.py`):**
  - Updated `COOKIES["visitor"]` to `("hostly_visitor", "/")` so global visitor cookies work across `/visitor/*` and `/c/<slug>` while staying isolated from `hostly_staff` (`/c`) and `hostly_platform` (`/platform`), with strict `AuthSession.audience == 'visitor'` enforcement.
  - Added `get_visitor()`, `@visitor_required`, and open-redirect-safe `safe_next_url()`, plus self-registration, constant-time login/lockout, own-profile update, `change_own_password()` reuse (revoking other active visitor sessions), and active-company safe metadata lookup (`active_company_entry_context()`).
- **Visitor Blueprint, Templates & Access Portal Activation (`app/web/visitor.py`, `app/__init__.py`, `app/web/public.py`, `app/templates/visitor/*`, `app/templates/public/access.html`, `app/templates/public/company.html`, `app/templates/company/login.html`, `app/static/css/layouts.css`, `app/static/css/components.css`):**
  - Registered `/visitor` blueprint (`visitor.login`, `visitor.register`, `visitor.logout`, `visitor.dashboard`, `visitor.book_visit` at `/visitor/book`, `visitor.account` / `/visitor/account/password`, `visitor.company_entry` at `/visitor/companies/<slug>`).
  - Activated Visitor Sign In on `/access?tab=visitor`, added `Book a visit` Stage 4 active-company selector navigation, added visitor entry links on `/c/<slug>`, fixed browser credential autofill across all four login portals (`autocomplete="username"` on Receptionist `login_id` and distinct `platform-*` / `visitor-*` input IDs on `/access`), and kept Stage 5+ modules honestly excluded.

## Stage 3 — Company Operating Hours, Holidays, Capacity, Receptionist Directory & Employees Filter Alignment

- Added additive Alembic migration `f6ff5c26f188` (`stage3_operating_hours_holidays_and_capacity`, chained after `dc105ec57318`; left unapplied on `hostly` until manual backup and review):
  - Extended `companies` with `timezone` (`VARCHAR(64)`, default `'UTC'`, non-blank check), `pending_expiry_hours` (`Integer`, default `48`, check `1..336`), and `slot_duration_minutes` (`Integer`, default `30`, check `IN (15, 20, 30, 45, 60)`).
  - Extended `departments` with `slot_capacity` (`Integer`, default `1`, check `1..500`) for D5 per-department concurrent slot capacity.
  - Added `company_hours` (unique `(company_id, day_of_week)`, `0..6`, open-window check) and `company_holidays` (unique `(company_id, holiday_date)`, non-blank name check) with forced PostgreSQL row-level security and D2 tenant isolation policies blocking platform context reads/writes.
- **Company Operating Hours, Capacity & Holidays (`app/services/scheduling.py`, `app/web/company_portal.py`, `app/templates/company/hours.html`):**
  - Added Company Admin `/c/<slug>/app/hours`, `/c/<slug>/app/hours/holidays`, and `/c/<slug>/app/hours/holidays/<id>/delete` for `tzdata`-backed timezone configuration, slot duration, configurable pending request expiry (default 48h), 7-day open/close hours, D5 department slot capacities, and holiday management with full audit logging (`company.hours_updated`, `company.holiday_added`, `company.holiday_removed`).
- **Read-only Receptionist Workspace & Company Identity (`app/templates/company/home.html`, `reception_departments.html`, `reception_employees.html`):**
  - Updated Receptionist `/c/<slug>/app/today` while preserving shared company cover/logo branding, and added read-only `/c/<slug>/app/reception/departments` (`employees_needed`, `slot_capacity`, active counts) and `/c/<slug>/app/reception/employees` (search, department & status filter, work contact, no credentials/staffing edits).
- **Employees Filter Alignment (`app/static/css/components.css`, `app/templates/company/employees.html`):**
  - Added `.filter-stack` / `.filter-hint` and moved `#q` helper text cleanly beneath `.filter-bar` so `Search employees`, `Department`, `Status`, `Search`, and `Clear` share one aligned baseline on desktop/tablet and wrap cleanly below `640px`, while preserving `Active employees`, `employees_needed`, and excluding `Total employees`.

## Stage 2 Workflow Corrections (A–I) — Direct Receptionist Accounts, Login Flow, Branding, Platform Links & Staffing

- Added additive Alembic migration `dc105ec57318` (`stage2_workflow_corrections_staff_and_staffing`, chained after `4eed65dfcf34`; left unapplied on `hostly` until manual backup and review):
  - Added `staff_users.login_id` (`VARCHAR(32)`, unique case-insensitively per company via partial index `uq_staff_users_company_login_id`), made `staff_users.email` nullable for receptionists while keeping `ck_staff_users_admin_email` for `company_admin`, added `ck_staff_users_receptionist_login_id` and `ck_staff_users_login_id_format`, backfilled `login_id` for any existing receptionist rows safely under forced RLS, and added `staff_users.must_change_password` (`Boolean`, default `false`).
  - Added `departments.employees_needed` (`Integer`, check `0..10000`, nullable so removed staffing rows clear to `NULL` without deleting department rows) and `company_applications.department_staffing` (`Text` JSON).
- **D3 policy note (Section B):** Kept single-use 72-hour D3 invitation links exclusively for `company_admin` accounts; intentionally replaced invitation links for `receptionist` accounts with direct creation (`full_name`, lowercase `login_id` `3–32` `[a-z0-9._-]`, password + confirmation), enable/disable controls, admin temporary-password resets, and mandatory password change (`must_change_password`) before workspace access (`app/services/staff_accounts.py`, `app/security/permissions.py`, `app/web/company_portal.py`, `company/receptionists.html`). Updated `app/cli.py` demo receptionist with `login_id="reception"`.
- **Company Portal & Suggestions (C, D):** Added rate-limited prefix suggestion endpoint `GET /api/companies/suggest` (active companies only, 2–40 chars `a-z0-9-`, max 8 `{code, name}` entries), accessible ARIA combobox on `/access?tab=company`, and dual-option `/c/<slug>/login` using `email` for Company Admin and `login_id` for Receptionist with constant-time dummy verification and identical generic errors.
- **Company Branding Header (E):** Added authenticated tenant-scoped asset route `GET /c/<slug>/app/branding/<kind>` (`X-Content-Type-Options: nosniff`, `Cache-Control: private`) and updated `company/home.html` to render the company cover image and overlapping logo with `spot-building.svg` and `.company-monogram` fallbacks.
- **Platform Governance & Overview (F, G):** Styled company governance actions with red `.btn-no` `Disable` (optional audit `reason`) for active companies and green `.btn-ok` `Re-enable` (`suspended -> active` only), and turned `/platform/` counts and recent application/company rows into direct links preserving D2 RLS boundaries.
- **Dynamic Department Staffing (H):** Implemented dynamic staffing row editing (`employees_needed` 0–10,000, `-`/`+` steppers, duplicate rejection, min-1-row removal guard, non-JS submit fallback) on both `/c/<slug>/onboarding/complete` and the new Company Admin `/c/<slug>/app/staffing` page (returning 403 to receptionists). Documented `"employees needed"` as planned additional hires per department distinct from `Employee` directory headcount (no `"available seats"` field exists in Hostly).
- **Password Toggle Consistency (I):** Positioned `.password-toggle` inside the right side of full-width `.password-wrap` inputs (`components.css`) and enabled `password_toggle=True` across all password forms (`auth/login.html`, `access.html`, `company/login.html`, `register.html`, `company/password.html`, `platform/password.html`, `company/token_form.html`, `company/receptionists.html`).

## Stage 2 Completion — Upload Limits, Branding & Document Access

- Added additive Alembic migration `4eed65dfcf34` (`stage 2 company branding metadata`, chained after `bf99e1e4e132`; pending manual backup & upgrade on development DB):
  - Added nullable `logo_stored_name`, `logo_content_type`, `cover_stored_name`, `cover_content_type` columns with unique filename constraints and paired-nullability checks on `companies`.
- Implemented pre-CSRF per-route `request.max_content_length` enforcement in `app/__init__.py` (`MAX_DOCUMENT_BYTES = 10 MB` on `/c/<slug>/onboarding/complete` [15 MB envelope] and `/register/respond/<token>` [11 MB envelope], keeping 2 MB default everywhere else), independent per-file limits (10 MB document, 2 MB per image), and friendly HTTP `413` error handling in `app/web/errors.py`.
- Added optional Company Logo and Cover Image inputs (`PNG`, `JPG/JPEG`, `WebP` verified via `RIFF....WEBP` magic bytes, stored outside `static/` under random names in `application_documents` with multi-file failure cleanup) and transferred logo/cover metadata onto active `Company` only on approval (`onboarding.approve_application`).
- Completed Platform Manager document access & review UI (`app/web/platform.py`, `applications.html`, `application_detail.html`, `components.css`):
  - Recorded `application.document_downloaded` and `application.document_previewed` audit events, added private preview route (`/preview` with `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'`, `X-Frame-Options: DENY`), and added private `/branding/logo` & `/branding/cover` asset endpoints.
  - Displayed company logos (or initials fallback) in Platform Manager application lists & review detail, applied green `.btn-ok` Approve and red `.btn-no` Reject styling while preserving two-step rejection confirmation and mandatory reasons, and corrected rejected-company `/c/<slug>/login` status wording per Decision B1.
- Added comprehensive Stage 2 tests in `tests/unit/test_onboarding_and_accounts.py` covering 10 MB documents, 2 MB images, WebP signatures, multi-file cleanup, approval branding transfer, download/preview audit logging, headers, path traversal, and cross-tenant isolation.

## Lagoon Stage 1 — Design System & Public Website

- Installed genuine SIL Open Font License (OFL) variable fonts from Google Fonts into `app/static/fonts/` while preserving `noto-sans-malayalam.ttf` (`100..900`):
  - `sora.ttf` (`100..800`, 111,400 bytes) + `sora-OFL.txt`
  - `source-sans-3.ttf` (`200..900`, 646,340 bytes) + `source-sans-3-OFL.txt`
- Updated `app/static/css/tokens.css` and `app/static/css/base.css` with the Lagoon palette (`#0b5f58` primary teal, `#08443f` deep teal, `#e0f0ee` mint, `#f3efe3`/`#faf7ef` ivory, `#13201f` ink, `#566762` muted, `#e0a64a` brass, role accents petrol `#12303a`, terracotta `#c96f52`, plum `#5b4b8a`), Lagoon `@font-face` declarations, preserved type-scale ratios, and dedicated `prefers-color-scheme: dark` overrides.
- Updated `app/static/css/components.css`, `app/static/css/layouts.css`, `app/static/js/app.js`, and documented all new Lagoon components in `app/templates/dev/design.html` (`/_design`), including pill buttons, frosted glass `.panel-glass` cards, `.eyebrow` / `.eyebrow-rule`, `.company-monogram`, `.hero-lagoon` + `.hero-panel-light`, and role accent styling while keeping Stage 2 component classes and responsive `821–1024px` tablet / `<= 820px` mobile breakpoints intact.
- Redesigned public pages (`home.html`, `about.html`, `features.html`, `how_it_works.html`, `contact.html`, `companies.html`, `company.html`, `access.html`) cleanly within strict CSP (`style-src 'self'`, `script-src 'self'`), preserving `app/static/brand/hostly-hero.svg` byte-for-byte, `hostly-mark.svg`, honest `Available`/`Planned` statuses, Stage 4 disabled Visitor Portal state, and company active-only visibility.
- Added Lagoon font, token, monogram, and CSP checks to `tests/unit/test_homepage.py`; verified 34 focused homepage tests and 169 total tests passing on `hostly_test`.

## Stage 2 — Onboarding, Accounts & Platform Restrictions

- Added chained Alembic migration `bf99e1e4e132` (`stage 2 onboarding tokens and d2 rls`):
  - Extended `company_applications` with `proposed_departments`, `staffing_needs`, and `employee_count`.
  - Added `staff_tokens` (72h invitations, 1h resets) and `application_response_tokens` (168h / 7-day info-request responses) with composite company foreign keys and forced RLS.
  - Enforced **D2** platform RLS restrictions: removed platform access from `departments` and `employees`, restricted `staff_users` and `staff_tokens` platform access to `role = 'company_admin'` only, and restricted `audit_logs` platform reads to platform/system events (`company_id IS NULL OR actor_audience IN ('platform', 'system')`).
- Implemented revised two-step company registration, dual-role login, and onboarding/company dashboard upgrades:
  - Simplified public registration (`/register`) to five fields (`Company Name`, `Company Code`, `Company Admin Email Address`, `Password`, `Confirm Password`) with password-match validation and show/hide password controls, creating an inactive company and active initial `company_admin` with a `scrypt` password hash.
  - Added restricted registration dashboard (`/c/<slug>/onboarding`) with workspace header, 5-step progress tracker, Company Admin & restricted Receptionist account sections, prominent `Company Registration Rejected` notification (with reason, rejection date, reference, and status), and completion form (`/c/<slug>/onboarding/complete`) with 12 predefined department checkboxes and duplicate-submission guard.
  - Added Company Admin Login / Receptionist Login segmented tabs with Company Code and server-enforced `login_role` validation on `/c/<slug>/login`, while keeping receptionist authentication disabled until approval and preserving password/audit/D3 invite security.
  - Upgraded `/c/<slug>/app/overview` with real database counts, Company Profile & Registration summary, and clearly labelled `Planned` Stage 3+ modules.
  - Retained the initial `company_admin`'s registration password on Platform Manager approval without generating a duplicate D3 invitation (keeping D3 invitations for additional Company Admins and Receptionists).
  - Updated Platform Manager rejection to a two-step confirmation flow requiring a non-empty rejection reason (`GET`/`POST /platform/applications/<id>/reject`), visible to the rejected company on both `/c/<slug>/login` and `/c/<slug>/onboarding` without resubmission.
- Implemented secure document uploads outside `static/` (`instance/uploads/` or `UPLOAD_FOLDER`) with magic-byte content verification (`%PDF-`, JPEG `FF D8 FF`, PNG `89 50 4E 47 0D 0A 1A 0A`), extension/content matching, 2 MB limit, random server filenames, orphan-file cleanup on error, and authorised Platform Manager attachment downloads.
- Implemented Platform Manager application review (`/platform/applications`), approval (pending `company_admin` + 72h D3 invite link shown once), rejection (preserving `/c/<slug>/login` reason), information request (168h single-use link shown once), cancellation, company suspension/reactivation (immediate session revocation on suspend), Company Admin invite/disable/1h reset (`/platform/companies/<id>`), platform audit log (`/platform/audit`), password change (`/platform/account/password`), and `recover-platform-manager` CLI command.
- Implemented Company Admin receptionist management (`/c/<slug>/app/receptionists`: invite, revoke, disable with immediate session revocation, 1h reset, and platform-issued admin invitation notices), staff activation (`/c/<slug>/invite/<token>`), password reset (`/c/<slug>/reset/<token>`), and self-service password change (`/c/<slug>/app/account/password`), plus grouped sidebar navigation and new `/_design` components.
- Updated `tests/conftest.py` (`ALL_TABLES` and tenant-context `Seed` helpers), D2 RLS assertions in `tests/security/test_tenant_isolation.py` and existing tests, and added comprehensive Stage 2 tests in `tests/unit/test_onboarding_and_accounts.py`.

## Stage 1 — Public Website

- Updated public navigation in `app/templates/layouts/public.html` with `Contact` before `Access Portal`, expanded footer links (`/about`, `/features`, `/how-it-works`, `/companies`, `/contact`, `/access`), and added a responsive mobile menu toggle button (plus mobile menu toggle in `app/templates/layouts/workspace.html`).
- Added `app/static/js/app.js` (loaded via `app/templates/layouts/base.html`) under strict CSP (`script-src 'self'`) for mobile navigation toggling and POST double-submit prevention.
- Refined design system in `app/static/css/tokens.css`, `components.css`, and `layouts.css`: set `--fs-h1` to `2rem–2.5rem`, added `.g` responsive card grids, `.chip-na` for Not Attended, explicit `821–1024px` two-column tablet layout, and `<= 820px` single-column mobile layout with `44px` touch targets; added new components to `/_design` (`app/templates/dev/design.html`) and `app/templates/components/macros.html`.
- Expanded `app/templates/public/home.html` with Find Your Company, six capability cards, short journey, and four benefit groups while preserving the hero and CTA.
- Updated `app/templates/public/about.html`, `features.html`, `how_it_works.html`, and `access.html`: removed `scikit-learn` and `plans/plan limits` claims, labelled unbuilt features as `Planned`, covered the full onboarding/visit/assistant-handover journeys, and redesigned `/access` into a centred 3-tab portal (Platform Manager, Company Login + disabled Stage 2 registration button, and honest Stage 4 Visitor Sign In panel) with pastel tokens (`#e5efe8`, `#f3ebdd`, `#e9f0f5`, `#f4e8e5`).
- Implemented `GET /contact` (`app/templates/public/contact.html` reading only configured `CONTACT_*` settings in `app/config.py`), `GET /companies` (`app/templates/public/companies.html` rate-limited active-company name search, 2–100 chars, max 20, reusing `like_pattern` from `app/services/directory.py`), and `GET /c/<slug>` (`app/templates/public/company.html`, active companies only; non-active companies return 404 while `/c/<slug>/login` continues showing status/reason).
- Updated `tests/unit/test_homepage.py` (including deliberately updating the homepage `<section` count test) with Stage 1 tests; all 154 tests pass.

## Stage 0 — Baseline

- Installed genuine, SIL Open Font License (OFL) variable fonts from the official Google Fonts repository into `app/static/fonts/`:
  - `bricolage-grotesque.ttf` (`200..800`, 408,496 bytes) + `bricolage-grotesque-OFL.txt`
  - `manrope.ttf` (`200..800`, 164,700 bytes) + `manrope-OFL.txt`
  - `noto-sans-malayalam.ttf` (`100..900`, 118 Malayalam codepoints in `U+0D00–U+0D7F`, 504,204 bytes) + `noto-sans-malayalam-OFL.txt`
- Removed the empty 0-byte `app/static/fonts/Bricolage_Grotesque.ttf` placeholder.
- Verified `app/static/css/base.css` `@font-face` weight ranges and URLs match the installed font files.
- Updated `README.md` to remove the `scikit-learn` claim and replace the `db init` / delete-`migrations/` instructions with chained Alembic migrations.
- Removed `tests/security/tenancy.py` after verifying it was byte-for-byte identical to `app/security/tenancy.py` and unreferenced anywhere.
- Verified `pg_roles` for `hostly_app` (`rolsuper = false`, `rolbypassrls = false`), `flask --app wsgi db current` (`b7c3e9d41a52`), `flask --app wsgi db check`, and the baseline test suite.
