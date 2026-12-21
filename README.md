# Hostly

Multi-tenant receptionist and visitor management platform (Flask, PostgreSQL, SQLAlchemy, Alembic).

## 1. Create the PostgreSQL databases (once)
In psql or pgAdmin, as a superuser:
```sql
CREATE USER hostly_app WITH PASSWORD 'change-me';
CREATE DATABASE hostly OWNER hostly_app;
CREATE DATABASE hostly_test OWNER hostly_app;
```

## 2. Run
```
python -m venv venv
venv\Scripts\activate          # Windows   (macOS/Linux: source venv/bin/activate)
pip install -r requirements-dev.txt
copy .env.example .env         # then edit SECRET_KEY and the database passwords
flask --app wsgi run --debug
```
Open http://127.0.0.1:5000/ and http://127.0.0.1:5000/_design (component preview, development only).

## 3. Test
```
pytest
```
Tests use `TEST_DATABASE_URL` and refuse to run against `DATABASE_URL`.

## 4. Database migrations
Never delete `migrations/` and never run `flask --app wsgi db init`. Applied migrations must stay unchanged; always add new chained migrations:
```
flask --app wsgi db migrate -m "describe the change"
flask --app wsgi db upgrade
```

## Layout
- `app/` application code (models, security, services, ai, ml, web, templates, static)
- `ml_lab/` Data Science work, separate from the web app
- `ml_artefacts/` trained models the app loads
- `tests/` automated tests

## AI Assistant & Gemini Configuration (Stage 8.2)
- **Default offline mode:** By default `ASSISTANT_PROVIDER=fake` and `GEMINI_LIVE_ENABLED=false`, so startup and `pytest` (`TestingConfig`) never issue real Gemini API requests.
- **Model & pricing:** Configured for **`gemini-3.5-flash-lite`** (`$0.30` / 1M input, `$2.50` / 1M output incl. thinking tokens; source: `https://ai.google.dev/gemini-api/docs/pricing`, verified 2026-12-21), converted with `ASSISTANT_USD_TO_INR=95.0` and a `1.25` (`+25%`) safety margin (`ASSISTANT_COST_SAFETY_MARGIN`). Unknown models/usage never fall back to zero cost.
- **Hard limits:** ₹500/calendar-month hard ceiling enforced via atomic PostgreSQL `FOR UPDATE` reservation/reconciliation on `assistant_usage`, plus `20` msgs/user/hr, `100` msgs/user/day, and `1,000` msgs/company/day.
- **Private key setup:** Put `GEMINI_API_KEY=...`, `ASSISTANT_PROVIDER=gemini`, and `GEMINI_LIVE_ENABLED=true` only in your local `.env` (never commit `.env`). Stage 8.2 automated tests verify behavior strictly via `FakeAIProvider` and mocked SDK responses; live Gemini API execution remains separate until manually enabled and tested.