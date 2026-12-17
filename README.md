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