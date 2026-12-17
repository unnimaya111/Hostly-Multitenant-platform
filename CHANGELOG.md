# Changelog

All notable changes to Hostly are recorded by stage.

## Stage 2 — Onboarding, Accounts & Platform Restrictions

- Added chained Alembic migration `bf99e1e4e132` (`stage 2 onboarding tokens and d2 rls`):
  - Extended `company_applications` with `proposed_departments`, `staffing_needs`, and `employee_count`.
  - Added `staff_tokens` (72h invitations, 1h resets) and `application_response_tokens` (168h / 7-day info-request responses) with composite company foreign keys and forced RLS.
  - Enforced **D2** platform RLS restrictions: removed platform access from `departments` and `employees`, restricted `staff_users` and `staff_tokens` platform access to `role = 'company_admin'` only, and restricted `audit_logs` platform reads to platform/system events (`company_id IS NULL OR actor_audience IN ('platform', 'system')`).
- Implemented public company registration (`/register`) and private 168-hour one-time information-request response flow (`/register/respond/<token>`) with `Cache-Control: no-store` and applicant reference + email verification; enabled `Register your company` on `/access`.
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
