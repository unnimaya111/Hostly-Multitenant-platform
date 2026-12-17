# Changelog

All notable changes to Hostly are recorded by stage.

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
