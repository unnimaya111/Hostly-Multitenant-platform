# Changelog

All notable changes to Hostly are recorded by stage.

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
