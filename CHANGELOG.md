# Changelog

All notable changes to Hostly are recorded by stage.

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
