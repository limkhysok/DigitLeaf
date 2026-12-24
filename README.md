# DigitLeaf

A full-stack web application for managing tobacco leaf operations, including farmer contracts, sack registration, tobacco purchasing, and returns.

---

## Project Structure

```text
DigitLeaf/
├── backend/
└── frontend/
```

---

## Backend

**Stack:** Python · FastAPI · SQLAlchemy · Alembic · PostgreSQL

```text
backend/
├── .env
├── alembic.ini
├── requirements.txt
├── alembic/
│   ├── env.py
│   ├── script.py.mako
│   ├── baseline.sql      # full schema, legacy tables included
│   ├── legacy_mysql/     # old MySQL migrations, for reference only
│   └── versions/
├── app/
│   ├── main.py
│   ├── admin/
│   ├── api/
│   ├── core/
│   ├── db/
│   └── domains/
│       ├── audit/
│       ├── auth/
│       ├── farmer_contrast/
│       ├── farmers/
│       ├── rbac/
│       ├── sack_registration/
│       ├── tobacco_purchase/
│       ├── tobacco_return/
│       └── users/
├── scripts/
│   ├── mysql_to_postgres.py
│   └── seed.py
└── uploads/
```

---

## Frontend

**Stack:** Next.js 14 (App Router) · TypeScript · Tailwind CSS · shadcn/ui · Turborepo

```text
frontend/
├── package.json
├── turbo.json
├── apps/
│   └── web/
│       ├── next.config.mjs
│       ├── package.json
│       ├── app/
│       │   ├── layout.tsx
│       │   ├── page.tsx
│       │   ├── (dashboard)/
│       │   │   ├── layout.tsx
│       │   │   ├── layout-client.tsx
│       │   │   ├── dashboard/
│       │   │   ├── farmer-contrast/
│       │   │   ├── profile/
│       │   │   ├── sack-registration/
│       │   │   ├── tobacco-purchase/
│       │   │   └── tobacco-return/
│       │   ├── 2fa-verify/
│       │   ├── layout/
│       │   └── login/
│       ├── components/
│       ├── hooks/
│       ├── lib/
│       └── public/
└── packages/
    ├── ui/
    ├── eslint-config/
    └── typescript-config/
```

---

## Getting Started (Local)

Run the backend and frontend directly on your machine. For a containerized alternative, see [Docker (local Compose)](#docker-local-compose) below.

### Prerequisites

- Python 3.11+
- Node.js 20+ and npm
- Docker Desktop, for the PostgreSQL 17 database (or your own PostgreSQL 17 built with ICU)

### 1. Clone

```bash
git clone <repo-url>
cd DigitLeaf
```

### 2. Database

Set these in `backend/.env`. The database is created with them the first time it starts.

```env
POSTGRES_USER="digitleaf"
POSTGRES_PASSWORD="<choose one>"
POSTGRES_HOST="127.0.0.1"
POSTGRES_PORT="5434"
POSTGRES_DB="digitleaf"
```

```bash
docker compose up -d db
```

It listens on host port **5434**, so it doesn't clash with a PostgreSQL already installed on 5432.

### 3. Backend setup

```bash
cd backend
python -m venv venv
# Windows
.\venv\Scripts\Activate.ps1
# macOS/Linux
source venv/bin/activate

pip install -r requirements.txt

# Create all tables
alembic upgrade head

# Optional: seed the initial 'limkhy' admin user
python -m scripts.seed

uvicorn app.main:app --reload
```

The API will be available at `http://localhost:8000` (docs at `http://localhost:8000/docs`).

### 4. Frontend setup

```bash
cd frontend
npm install
npm run dev
```

The app will be available at `http://localhost:3000`. It expects the API at the URL set in `frontend/.env` (`NEXT_PUBLIC_BACKEND_URL`, defaults to `http://localhost:8000/api/v1`).

---

## Docker (local Compose)

`docker-compose.yml` runs the **database**, **backend** and **frontend** in containers. The data lives in the `pgdata` volume and survives `docker compose down`. `docker compose down -v` **deletes it**.

There is no image registry or CI/CD pipeline — this only builds images locally.

### Docker prerequisites

- Docker Desktop (or Docker Engine + Compose plugin)
- `backend/.env` and `frontend/.env` present (see local setup above)

### Run

```bash
docker compose up --build
```

- Backend: `http://localhost:8000` (docs at `/docs`), runs `alembic upgrade head` on startup before starting uvicorn
- Frontend: `http://localhost:3000`

Uploaded files are bind-mounted to `backend/uploads` so they persist across container restarts. Stop everything with `docker compose down`.

---

## Moving data from MySQL

`scripts/mysql_to_postgres.py` copies every table from an old MySQL database. It only reads from MySQL, which must be at Alembic revision `194da953f1d2`.

```bash
cd backend
pip install pymysql
alembic upgrade head
python -m scripts.mysql_to_postgres "mysql://user:password@host:3306/dbname"
```

Add `--replace` to overwrite data already in PostgreSQL. MySQL's `0000-00-00` dates become `NULL`. Views are not copied.

Back up and restore:

```bash
docker compose exec -T db sh -c 'pg_dump -U $POSTGRES_USER -Fc $POSTGRES_DB' > digitleaf.dump
docker compose exec -T db sh -c 'pg_restore -U $POSTGRES_USER -d $POSTGRES_DB --clean --if-exists' < digitleaf.dump
```
