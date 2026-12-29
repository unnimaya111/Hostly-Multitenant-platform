# Hostly — AI-Powered Multi-Tenant Reception & Visitor Management Platform

<p align="center">
**A centralized platform for smarter reception, visitor management, recruitment, and company communication.**
</p>

---

## Overview

**Hostly** is an AI-powered, multi-tenant web platform designed to modernize reception and visitor management across multiple organizations.

It provides each registered company with a dedicated workspace to manage visitors, appointments, departments, employees, recruitment activities, company information, and internal reception workflows.

Hostly combines traditional business management capabilities with machine learning and generative AI to provide a more intelligent and efficient reception experience.

Its architecture is designed around company-level data isolation, role-based permissions, and secure backend operations.

## Key Features

### Multi-Tenant Company Management
- Centralized platform administration.
- Company registration and approval workflows.
- Dedicated workspaces for individual companies.
- Company-specific information and operational settings.
- Tenant-aware data access and database-level security.

### Role-Based Workspaces

Hostly provides separate interfaces and permissions for different responsibilities:

| Role | Responsibilities |
|---|---|
| Super Admin | Platform-level company management and oversight. |
| Company Admin | Company configuration, departments, staff records, recruitment, and business information. |
| Receptionist | Visitor and appointment handling, reception workflows, and permitted recruitment operations. |
| Visitor | Public company information, registration, appointments, applications, and assistant interactions. |

### Visitor & Appointment Management
- Visitor registration and management.
- Appointment requests and approval workflows.
- Appointment rescheduling and cancellation.
- Receptionist appointment management.
- Walk-in visitor handling.
- Appointment availability based on company operating schedules.

### Recruitment Management
- Company-specific job vacancies.
- Public vacancy listings for eligible companies.
- Visitor registration and application workflows.
- Secure CV document handling.
- Application review and recruitment workflows.
- Employee record creation following successful hiring.

### Company Operations
- Department management.
- Employee directory and staff records.
- Company operating hours.
- Holiday and closure management.
- Company-specific information and approved knowledge.
- Company-level dashboards and analytics.

### AI-Powered Assistant
Hostly includes a company-aware conversational assistant designed to help visitors access relevant information.

Its capabilities include:
- Answering questions using approved company knowledge.
- Providing company-specific information.
- Supporting visitor and appointment-related interactions.
- Guiding visitors through relevant platform workflows.
- English and Malayalam language handling.
- Controlled actions with confirmation workflows where required.

The assistant is designed to respect the current company context and the permissions of the user interacting with it.

### Machine Learning
Hostly incorporates machine learning for selected text-understanding tasks.

The ML components include:
- Visitor intent classification.
- Department classification.
- FAQ-related classification.
- Sentiment analysis.
- Prediction confidence handling.

Machine learning predictions are used as supporting signals rather than unrestricted authority over business operations.

Training datasets and model evaluation information are maintained separately from the main application.

---

## Technology Stack

| Area | Technologies |
|---|---|
| Programming Language | Python |
| Backend Framework | Flask |
| Database | PostgreSQL |
| ORM | SQLAlchemy |
| Database Migrations | Alembic |
| Frontend | HTML, CSS, JavaScript |
| UI Framework | Bootstrap |
| Machine Learning | Scikit-learn |
| Natural Language Processing | TF-IDF and text preprocessing |
| Generative AI | Gemini integration |
| Testing | Pytest |
| Version Control | Git and GitHub |

## System Architecture

Hostly follows a layered architecture:

1. **Presentation Layer** — Role-specific interfaces for visitors, receptionists, company administrators, and platform administrators.
2. **Application Layer** — Flask routes, services, authentication, validation, and business logic.
3. **Security Layer** — Role-based authorization, company-context enforcement, and PostgreSQL Row-Level Security.
4. **AI/ML Layer** — Intent and text classification, sentiment analysis, company knowledge retrieval, and controlled generative AI responses.
5. **Data Layer** — PostgreSQL database, SQLAlchemy models, and Alembic-managed schema migrations.

## Security & Data Isolation

Security is a core architectural requirement of Hostly.

The platform incorporates:

- Multi-tenant company-level data isolation.
- Backend-enforced role permissions.
- PostgreSQL Row-Level Security (RLS).
- Server-side company context.
- Password-based authentication.
- CSRF protection.
- Content Security Policy (CSP).
- Controlled document access and private CV storage.
- Database schema changes managed through Alembic migrations.

Company-owned information must remain within its authorized company context.

## Project Structure

The application is organized into separate modules for its major responsibilities, including:

- `app/` — Main Flask application.
- `app/ai/` — AI assistant and assistant-related functionality.
- `app/ml/` — Machine learning components.
- `migrations/` — Alembic database migrations.
- `data/` — Machine learning datasets and supporting data.
- `ml_artefacts/` — Trained model artefacts and evaluation information.
- `tests/` — Automated application and integration tests.
- `templates/` — HTML templates.
- `static/` — CSS, JavaScript, images, and other frontend assets.

## Getting Started

### Prerequisites

Before running Hostly, ensure that you have:

- Python 3.11 or a compatible supported Python version.
- PostgreSQL.
- Git.
- A virtual environment.

### 1. Clone the Repository

```bash
git clone <YOUR_REPOSITORY_URL>
cd hostly
```

### 2. Create a Virtual Environment

**Windows:**

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

### 3. Install Dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure Environment Variables

Create a local `.env` file using the safe example configuration provided in the repository:

```powershell
Copy-Item .env.example .env
```

Update the local configuration with your PostgreSQL connection details and any required application settings.

**Important:** Never commit `.env` or expose database passwords, secret keys, API keys, or other credentials.

### 5. Create the PostgreSQL Database

Create a PostgreSQL database for the application using your PostgreSQL administration tools.

Configure the application to connect to that database through its environment settings.

### 6. Apply Database Migrations

After configuring the database connection:

```bash
flask db upgrade
```

### 7. Start the Application

```bash
flask run
```

Open the local address displayed by Flask in your browser.

> Setup commands may need to be adjusted to match the application's configured Flask entry point and environment.

## Machine Learning Models

Hostly uses trained machine learning models for selected classification tasks.

The training process is available through the Flask CLI:

```bash
flask train-models
```

Model artefacts and supporting evaluation information are maintained separately from the application interface.

Training datasets should be treated according to their documented origin. Synthetic training data must not be represented as real customer data.

## Testing

Hostly uses Pytest for automated testing.

Run the test suite with:

```bash
pytest
```

The tests cover application functionality and important security boundaries, including company-level data access and role-based workflows.

## Configuration & External Services

Some assistant capabilities can use an external generative AI provider.

Live AI integration depends on the corresponding environment configuration and provider credentials. The application also supports a non-live assistant configuration for development and testing.

External API credentials should always remain in local environment configuration and must never be committed to the repository.

## Development Principles

Hostly is developed with the following principles:

- Security and tenant isolation by design.
- Clear separation of responsibilities.
- Role-based access control.
- Database integrity and migration safety.
- Testable business logic.
- Controlled AI-assisted workflows.
- Maintainable and modular application structure.

## Project Status

Hostly is an actively developed software project. Its features, integrations, and operational configuration may evolve as development continues.

For production use, deployment configuration, database backups, monitoring, security review, and external service credentials must be configured appropriately.

## License

No open-source license has been specified yet. Unless a license is added to this repository, all rights remain with the copyright holder.

---

**Hostly — Making reception and visitor management more intelligent, organized, and connected.**
