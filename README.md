# Fastora

Fastora is a quick-commerce grocery delivery web application built with Django, Django REST Framework, PostgreSQL, and an HTML/JS storefront. It supports Express (15-minute) and Scheduled Neighbourhood Pooled micro-delivery, atomic stock and slot reservations, pre-dispatch order cancellation, payment verification/refunds, rider fulfillment, and operational analytics.

## Tech Stack

- **Backend**: Python 3.13, Django 6.0.7, Django REST Framework 3.18.3
- **Database**: PostgreSQL (`psycopg2-binary`)
- **Frontend**: Django Templates, HTML5, CSS3, Vanilla JavaScript
- **Authentication**: Django Session Authentication & Basic Authentication (DRF)
- **Containerization**: Docker & Docker Compose

## Deferred v2 Scope (SRS Sections 2.1 & 9.2)

Per Fastora SRS Sections 2.1 and 9.2, the following modules are **intentionally deferred as optional v2 enhancements** and are not part of the v1 runtime stack:
- **Customer Memberships / Subscription Plans**
- **Redis, Celery, and Django Channels** (v1 executes stock/slot reservations and batch matching inside synchronous `transaction.atomic()` database transactions with PostgreSQL `SELECT ... FOR UPDATE` row locks, and uses lightweight client-side polling on order tracking pages)

## User Roles (`apps/accounts/models.py`)

| Role Constant | Value | Capabilities |
| :--- | :--- | :--- |
| `ROLE_CUSTOMER` | `customer` | Browse products, manage cart & addresses, checkout, cancel pre-dispatch orders, verify payments |
| `ROLE_DELIVERY_PARTNER` | `delivery_partner` | View assigned batches & express orders, update delivery statuses (`PICKED_UP`, `DELIVERED`, `FAILED`), confirm COD collection |
| `ROLE_STORE_OPERATOR` | `store_operator` | View and update dark-store inventory stock levels and prices |
| `ROLE_DISPATCHER` | `dispatcher` | Run batch pooling, assign riders & release batches, dispatch express orders, issue refunds, access analytics reports |
| `ROLE_ADMIN` | `admin` | Full operational and reporting access (`is_dispatcher()` returns `True`); full Django Admin access when `is_staff`/`is_superuser` is enabled |

## Project Structure

```text
Fastora/
├── backend/
│   ├── apps/
│   │   ├── accounts/       # Custom User model, roles, auth APIs, and delivery addresses
│   │   ├── analytics/      # Operational & smart-delivery-economics reporting (FR-67)
│   │   ├── carts/          # Guest session & authenticated cart management + merge on login
│   │   ├── delivery/       # Zones, rolling slots, fee rules, batch pooling, rider & dispatcher workflows
│   │   ├── inventory/      # Dark-store stock tracking and atomic row-locked reservations
│   │   ├── orders/         # Order checkout, snapshots, and pre-dispatch cancellation
│   │   ├── payment/        # Online verification, HMAC webhooks, COD rules, and refunds
│   │   └── products/       # Categories, products, and seed_fastora management command
│   ├── common/             # Shared domain exceptions (400/403/404/409)
│   ├── fastora/            # Django settings, root URLs, and template views
│   ├── .env.example        # Sample environment variables
│   ├── manage.py
│   └── requirements.txt
├── docs/
│   └── API_DOCUMENTATION.md
├── frontend/
│   └── templates/          # Storefront, checkout, orders, rider, and dispatcher templates
├── Dockerfile
├── docker-compose.yml
└── README.md
```

## Local Setup Instructions

### 1. Prerequisites

- Python 3.11+ (3.13 recommended)
- PostgreSQL 15+ running locally

### 2. Clone and create virtual environment

```bash
git clone <repository-url>
cd Fastora/backend
python -m venv myenv
# Linux/macOS:
source myenv/bin/activate
# Windows PowerShell:
.\myenv\Scripts\Activate.ps1
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment & database

Copy `backend/.env.example` to `backend/.env` and adjust credentials if needed:

```bash
cp .env.example .env
```

Create the PostgreSQL database (`fastora_db` by default):

```sql
CREATE DATABASE fastora_db;
```

### 5. Apply migrations

```bash
python manage.py migrate
```

### 6. Seed initial data (`seed_fastora.py`)

Run the idempotent seed command from `backend/`:

```bash
python manage.py seed_fastora
```

This creates:
- Default admin superuser (`admin` / `admin123`)
- 8 product categories and sample products with dark-store inventory (`DARK_STORE_01`)
- 3 active Pune delivery zones (`411038`, `411014`, `411045` hubs)
- Rolling 1-hour delivery slots (07:00–22:00 for today and tomorrow, 15-minute cutoff)
- `EXPRESS` and `SCHEDULED_POOLED` delivery fee rules per zone

### 7. Run the development server & tests

```bash
python manage.py runserver
```

Run the full test suite (including concurrency `TransactionTestCase` tests):

```bash
python manage.py test apps
```

Open `http://127.0.0.1:8000/` in your browser.

## Docker Setup

Run PostgreSQL and Django together using `backend/.env.example` defaults:

```bash
docker-compose up --build
```

In a second terminal, seed initial data inside the running container:

```bash
docker-compose exec web python manage.py seed_fastora
```

See [docs/API_DOCUMENTATION.md](docs/API_DOCUMENTATION.md) for the complete endpoint reference.
