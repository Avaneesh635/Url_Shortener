# URL Shortener + Click Analytics

A modular, production-patterned URL shortener and analytics backend (with a minimal developer UI) built with **FastAPI**, **PostgreSQL (Prisma)**, and **Redis (Upstash)**. Designed to demonstrate real backend engineering patterns: connection pooling, relational modeling with B-Tree indexes, Redis-cached redirects, click analytics with `LEFT JOIN`s, `bcrypt` + JWT auth with live role checks, RBAC + ownership isolation, rate limiting, and `pytest` coverage.

---

## Tech Stack

- **Web Framework:** FastAPI + Uvicorn (modular `APIRouter` architecture)
- **Database:** Cloud PostgreSQL via `psycopg` (v3) + `psycopg_pool.ConnectionPool` (`dict_row`)
- **Cache & Rate Limiting:** Cloud TLS Redis (`rediss://`) via `redis-py`
- **Authentication & Security:** `bcrypt` salted hashing, `PyJWT` (HS256), `HTTPBearer`, Pydantic `HttpUrl` validation
- **Testing:** `pytest` + FastAPI `TestClient`

---

## System Architecture

```text
[ Browser / Client ]
        │  HTTP + Authorization: Bearer <JWT>
        ▼
[ FastAPI App (main.py) ]
   ├── Auth & RBAC (auth.py)     ──▶ bcrypt + JWT + live DB role lookup + login rate limit
   ├── Links & Redirect (links.py) ─▶ 307 Redis-cached redirects, click logs, analytics, ownership
   └── lifespan + get_db (db.py) ──▶ borrows/returns warm Postgres connections
        │
        ├──────────────────────────────────────┐
        ▼                                      ▼
[ Upstash Redis (RAM / TLS) ]       [ Prisma PostgreSQL (Disk / ACID) ]
  • url:code:{short_code} (ex=300)    • url_users
  • url:links:stats       (ex=60)     • url_links  (FK -> url_users, UNIQUE short_code)
  • url:rate:login:{ip}   (429)       • url_clicks (FK -> url_links)
  • url:rate:link:{id}    (429)
```

---

## Database Schema & Indexes (`init_db.py`)

Tables use the `url_` prefix inside the `public` schema and are created idempotently during server startup (`lifespan`):

| Table | Key Columns & Constraints | Purpose |
| :--- | :--- | :--- |
| **`url_users`** | `id` (`IDENTITY PK`), `username` (`UNIQUE NOT NULL`), `hashed_pass`, `role` (`CHECK` `'user'` or `'admin'`, default `'user'`) | Stores user accounts and roles. |
| **`url_links`** | `id` (`IDENTITY PK`), `user_id` (`FK -> url_users.id ON DELETE CASCADE`), `short_code` (`UNIQUE NOT NULL`), `long_url`, `created_at` (`TIMESTAMPTZ`) | Maps short codes to destination URLs. |
| **`url_clicks`** | `id` (`IDENTITY PK`), `link_id` (`FK -> url_links.id ON DELETE CASCADE`), `user_agent`, `clicked_at` (`TIMESTAMPTZ`) | Audit log of every redirect hit. |

### B-Tree Indexes
- `url_links(short_code)` — automatically indexed via `UNIQUE` for fast redirect lookups on cache misses.
- `idx_url_links_user_id` (`url_links.user_id`) — speeds up per-user link queries (`WHERE user_id = %s`).
- `idx_url_clicks_link_id` (`url_clicks.link_id`) — speeds up click `COUNT(*)` and `LEFT JOIN` aggregations.
- `idx_url_clicks_clicked_at` (`url_clicks.clicked_at`) — speeds up recent-clicks time-ordered queries.

---

## Security, Caching & Rate Limiting

- **Open-Redirect / XSS Protection:** `LinkCreate` uses Pydantic's `HttpUrl`, rejecting non-HTTP schemes such as `javascript:alert(1)` (`422`). The UI escapes all dynamic strings with `esc()`.
- **Salted Slow Hashing & Live RBAC:** Passwords use `bcrypt` (`gensalt` / `hashpw` / `checkpw`). `get_current_user` verifies the HS256 JWT (`401`) and fetches the live user/role from `url_users` so role promotions apply immediately.
- **Ownership Isolation:** Customers only see and manage their own links (`403` when accessing another user's `/links/{id}/stats` or deleting their link).
- **Redis Cache-Aside Redirects (`GET /r/{short_code}`):**
  - Checks `url:code:{short_code}` in Redis first (`ex=300`), setting `X-Cache-Source: redis` or `postgres`.
  - Records every hit in `url_clicks` and invalidates `url:code:{short_code}` when a link is deleted.
- **Redis Global Stats Cache (`GET /links/stats`):** Admin-only aggregate counts cached for `60s` (`ex=60`), invalidated on link creation, clicks, and deletion.
- **Redis Rate Limiting (`INCR` + `EXPIRE`):**
  - `url:rate:login:{ip}` — max **5** attempts / 60s (`429`).
  - `url:rate:link:{user_id}` — max **10** links created / 60s (`429`).

---

## API Endpoints

### Auth (`/auth`)
| Method | Path | Access | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/auth/register` | Public | Register a new `'user'` account (`201`, `400` on duplicate). |
| `POST` | `/auth/login` | Public (Rate-limited) | Verify password and issue HS256 JWT (`200`, `401`, `429`). |
| `GET` | `/auth/me` | Authenticated | Return current user's live `id`, `username`, and `role`. |
| `POST` | `/auth/promote` | Admin only (`403`) | Promote a user to `'admin'` (`404` if missing). |

### Links, Redirect & Analytics
| Method | Path | Access | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/links` | Authenticated (Rate-limited) | Create a short link (`custom_code` or random 6-char code) and warm Redis cache (`201`). |
| `GET` | `/links` | Authenticated | Paginated list (`?page=1&limit=10`) with `LEFT JOIN` click counts; scoped by role. |
| `GET` | `/links/stats` | Admin only (`403`) | Global link & click counts (`redis` cached `60s` or `postgres`). |
| `GET` | `/links/{link_id}/stats` | Owner or Admin (`403`) | Total clicks and last 10 click records for a link. |
| `DELETE` | `/links/{link_id}` | Owner or Admin (`403`) | Delete a link and invalidate its Redis cache. |
| `GET` | `/r/{short_code}` | Public | `307` redirect via Redis cache (or Postgres fallback) and log click. |

### System
| Method | Path | Access | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/` | Public | Serves the minimal developer UI (`index.html`). |
| `GET` | `/health` | Public | Verifies live connectivity to PostgreSQL and Redis. |

---

## Project Structure

```text
url_shortener/
├── .env                  # Local secrets (gitignored — fill with your own URLs)
├── .env.example          # Template for required environment variables
├── .gitignore            # Excludes .env, venv/, __pycache__/, .pytest_cache/
├── pytest.ini            # Configures pythonpath = . and testpaths = tests
├── requirements.txt      # Python dependencies
├── db.py                 # Postgres ConnectionPool, Redis client, get_db()
├── init_db.py            # Idempotent table & B-Tree index creation
├── auth.py               # Registration, login, JWT, RBAC, login rate limiter
├── links.py              # Shortener CRUD, 307 redirect cache, click analytics
├── main.py               # FastAPI app, lifespan, CORSMiddleware, /health, UI route
├── index.html            # Minimal developer UI
└── tests/
    ├── conftest.py       # Session TestClient, admin_headers, & pytest_* user cleanup
    ├── test_auth.py      # Auth & 429 rate-limit tests
    ├── test_links.py     # Redirect cache hit/miss, HttpUrl 422, ownership 403 tests
    └── test_analytics.py # Admin RBAC 403, global stats cache invalidation, & promote tests
```

---

## Setup & Running Locally

1. Fill in `url_shortener/.env` (see `.env.example`):
   ```env
   DATABASE_URL="postgres://USER:PASSWORD@HOST:5432/postgres?sslmode=require"
   REDIS_URL="rediss://default:PASSWORD@HOST.upstash.io:6379"
   SECRET_KEY="your_64_char_random_hex_key"
   ```
2. Create its isolated virtual environment and install dependencies:
   ```bash
   cd url_shortener
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```
3. Run the automated test suite (cleans up its temporary `pytest_*` users automatically on teardown):
   ```bash
   pytest -v
   ```
4. Start the server:
   ```bash
   uvicorn main:app --reload
   ```
   - **Minimal UI:** `http://127.0.0.1:8000/`
   - **API Docs:** `http://127.0.0.1:8000/docs`

5. **Promote your first admin:** Register a user, then run in PostgreSQL:
   ```sql
   UPDATE url_users SET role = 'admin' WHERE username = 'your_username';
   ```
