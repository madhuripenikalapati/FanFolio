# FanFolio — Backend

> AI-powered creator underwriting platform. Fans invest fractional shares of a creator's future ad revenue. Backed by a multi-source signal pipeline, LLM synthesis, and conservative (P10) revenue forecasting.

---

## Table of Contents

1. [Product Overview](#1-product-overview)
2. [Tech Stack](#2-tech-stack)
3. [Authentication — Fan vs Creator](#3-authentication--fan-vs-creator)
4. [Data Model](#4-data-model)
5. [API Reference](#5-api-reference)
6. [Scalability Architecture](#6-scalability-architecture)
7. [Analysis Pipeline](#7-analysis-pipeline)
8. [Cooldown System](#8-cooldown-system-cibil-like)
9. [Getting Started](#9-getting-started)
10. [Environment Variables](#10-environment-variables)

---

## 1. Product Overview

Fanzfolio lets fans **invest in YouTube creator channels** by purchasing fractional shares of their future ad revenue — similar to how Zerodha lets retail investors buy equity, but for creator monetisation.

**Core flows:**

- **Creator** signs in with Google, submits their channel, receives an AI Underwriting Report, opens an investment offer
- **Fan** signs in with Google, browses active offers, buys shares, earns proportional revenue distributions each month

---

## 2. Tech Stack

| Layer | Choice | Reason |
|---|---|---|
| Web framework | **FastAPI** | Async-native, automatic OpenAPI docs, Python type safety |
| Database | **PostgreSQL** | ACID transactions for financials, JSONB for analysis data, asyncpg for speed |
| ORM | **SQLAlchemy 2.0** async | Modern async API, connection pooling, Alembic migrations |
| Auth | **Google Sign-In + JWT** | No password management; JWT access tokens + rotating refresh tokens |
| AI / LLM | **Groq** (llama-3.3-70b-versatile) | Fast inference via OpenAI-compatible client |
| HTTP client | **HTTPX** | Async, used for YouTube API, Google tokeninfo, news/social collectors |
| Package manager | **UV** | Fast, lockfile-based, replaces pip + requirements.txt |

### Why PostgreSQL?

- **ACID for investments** — financial transactions (buying shares, revenue distributions) require strong consistency. MongoDB/DynamoDB sacrifice this.
- **JSONB columns** — stores analysis/underwriting report data without schema rigidity, while still being queryable.
- **asyncpg** — fastest async PostgreSQL driver in Python (Zerodha-grade throughput).
- **No ORM lock-in** — SQLAlchemy 2.0 supports raw SQL when needed for complex financial queries.

---

## 3. Authentication — Fan vs Creator

### Why two roles?

| Role | What they do |
|---|---|
| **Fan** | Browses creator profiles, reads underwriting reports, **invests** in creators |
| **Creator** | Submits their YouTube channel for AI analysis, opens investment offers |

### How role is captured in the database

Role is chosen **once** by the user during their very first sign-in. It is stored in the `users.role` column (`ENUM fan | creator`) and is **never changed after creation**.

### First-time sign-in flow

```
 Mobile / Web Frontend

  Step 1: Show selection screen
    +-----------------------+   +----------------------------+
    |  I'm a Fan            |   |  I'm a Creator             |
    |  (I want to invest)   |   |  (I want to submit         |
    |                       |   |   my channel)              |
    +-----------------------+   +----------------------------+

  Step 2: User taps "Sign in with Google"
    -> Google SDK returns an ID token

  Step 3: Frontend calls:
    POST /api/v1/auth/google
    { "google_id_token": "eyJ...", "role": "fan" }
              OR
    { "google_id_token": "eyJ...", "role": "creator" }
```

```
 FanFolio API (POST /api/v1/auth/google)

  1. Verify ID token with Google tokeninfo endpoint
  2. Look up user by google_id in users table
     |
     +-- NOT FOUND (new user):
     |     -> INSERT users SET role = 'fan' (or 'creator')
     |        role is LOCKED from this point forward
     |
     +-- FOUND (returning user):
           -> UPDATE profile fields only (name, avatar)
              role field in request body is IGNORED

  3. Issue JWT access token (30 min) + refresh token (30 days)
  4. Return { access_token, refresh_token, user }
```

### Returning user sign-in

```json
{ "google_id_token": "eyJ...", "role": null }
```

The `role` field is optional for returning users. The stored `users.role` from the DB is used.

### Token lifecycle

```
Access Token  ---- 30 min ----> expires -> use refresh token
Refresh Token ---- 30 days ---> POST /auth/refresh -> new pair (rotation)
                                                       old refresh token revoked
```

Refresh tokens are stored as **SHA-256 hashes** in the database. The raw token is never persisted.

### Role-based access control (RBAC)

Three dependency functions in `app/core/deps.py`:

- **`get_current_user`** — any authenticated user (fan or creator)
- **`require_fan`** — returns 403 unless `user.role == "fan"`
- **`require_creator`** — returns 403 unless `user.role == "creator"`

---

## 4. Data Model

### Entity Relationship Overview

```
users (1) ---------------------- (N) refresh_tokens
  |                                       
  | role=creator              role=fan
  |                              |
  +---- (1) creators            (N) investments
               |                      |
               +---- (N) creator_analyses
               |
               +---- (N) investment_offers (1) ---- (N) investments
```

### Table Definitions

#### `users`

Central identity table. One row per person, regardless of role.

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `google_id` | VARCHAR UNIQUE | Google `sub` claim — primary lookup key |
| `email` | VARCHAR UNIQUE | From Google ID token |
| `full_name` | VARCHAR | Synced from Google on every sign-in |
| `avatar_url` | TEXT | Synced from Google |
| `role` | ENUM `fan` / `creator` | **Set once at first sign-in. Immutable.** |
| `is_active` | BOOLEAN | Soft-disable accounts without deleting |
| `is_verified` | BOOLEAN | `email_verified` from Google token |
| `kyc_status` | ENUM `not_started` / `pending` / `verified` / `rejected` | Required before fan can invest real money |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |

#### `refresh_tokens`

One row per active session. Implements secure refresh-token rotation.

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `user_id` | UUID FK -> users CASCADE | |
| `token_hash` | VARCHAR(64) UNIQUE | SHA-256 of raw token. Raw token is never stored. |
| `expires_at` | TIMESTAMPTZ | 30 days from issue |
| `revoked` | BOOLEAN | Set to `true` on use (rotation) or logout |
| `user_agent` | TEXT | For session labelling in a device list |
| `created_at` | TIMESTAMPTZ | |

#### `creators`

A creator's cross-platform identity. Linked to a `users` row (the creator account).

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `user_id` | UUID FK -> users SET NULL | Creator's account. Nullable for pre-auth backfill. |
| `youtube_channel_id` | VARCHAR UNIQUE | Resolved after YouTube API call |
| `handle_normalized` | VARCHAR UNIQUE | Canonical form of channel input (`@handle` or `UCxxx`). Used for cooldown dedup. |
| `name` | VARCHAR | Display name from YouTube |
| `handle` | VARCHAR | Raw YouTube handle |
| `thumbnail_url` | TEXT | |
| `instagram_username` | VARCHAR | Persisted across analyses for reuse |
| `twitter_handle` | VARCHAR | X / Twitter handle |
| `tiktok_handle` | VARCHAR | |
| `facebook_url` | VARCHAR | Facebook page/profile URL |
| `linkedin_url` | VARCHAR | |
| `analysis_cooldown_until` | TIMESTAMPTZ | CIBIL-like lock. Re-analysis blocked until this timestamp. |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |

#### `creator_analyses`

One row per analysis run. Stores all signals and the final AI report as JSONB.

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `creator_id` | UUID FK -> creators | |
| `status` | ENUM `pending` / `processing` / `completed` / `failed` | |
| `upcoming_video` | JSONB | Optional: title, genre, release date for context |
| `youtube_data` | JSONB | Channel stats, recent videos, engagement |
| `instagram_data` | JSONB | Instagram profile + recent posts metrics |
| `twitter_data` | JSONB | X / Twitter — tweets, engagement metrics |
| `facebook_data` | JSONB | Facebook page — posts, likes, shares metrics |
| `trends_data` | JSONB | Google Trends signals |
| `news_data` | JSONB | News sentiment |
| `social_data` | JSONB | TikTok, LinkedIn, other Apify-sourced data |
| `life_events` | JSONB | LLM-detected: hiatus, controversy, milestones |
| `controversy_signals` | JSONB | LLM risk flags |
| `scores` | JSONB | growth, engagement, monetization, platform_risk, overall |
| `forecast` | JSONB | P10/P50/P90 views + revenue over 12 months |
| `revenue_proxy` | JSONB | CPM x views x monetised fraction estimate |
| `narrative` | TEXT | LLM investment thesis paragraph |
| `underwriting_report` | JSONB | Full structured AI Underwriting Report |
| `error` | TEXT | Error message if status = failed |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |

#### `investment_offers`

A fundraising round opened by a creator, grounded in an underwriting report.

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `creator_id` | UUID FK -> creators | |
| `analysis_id` | UUID FK -> creator_analyses | The report backing this offer |
| `title` | VARCHAR | e.g. "Varun Mayya - Q1 2026 Revenue Share" |
| `description` | TEXT | |
| `status` | ENUM `draft` / `active` / `closed` / `cancelled` | |
| `target_raise_usd` | NUMERIC(12,2) | Total fundraise target |
| `shares_offered_pct` | NUMERIC(5,2) | % of future ad revenue offered to investors |
| `share_price_usd` | NUMERIC(8,2) | Price per share |
| `total_shares` | INTEGER | |
| `shares_sold` | INTEGER | Incremented atomically on each investment |
| `min_investment_usd` | NUMERIC(8,2) | |
| `max_investment_usd` | NUMERIC(8,2) | NULL = no cap |
| `offer_start_at` | TIMESTAMPTZ | |
| `offer_end_at` | TIMESTAMPTZ | |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |

#### `investments`

A fan's purchase of shares in an offer.

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `offer_id` | UUID FK -> investment_offers | |
| `fan_id` | UUID FK -> users | Must have `role = fan` |
| `shares_purchased` | INTEGER | |
| `amount_invested_usd` | NUMERIC(10,2) | shares x share_price_usd at time of purchase |
| `status` | ENUM `pending` / `confirmed` / `cancelled` / `refunded` | |
| `payment_ref` | VARCHAR | Payment gateway transaction ID |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |

### Migration Chain

```
ca52dfcce72d  initial_tables (creators, creator_analyses)
     |
b7e4f8a2c391  add_upcoming_video_and_underwriting_report
     |
c3f2d1a9e047  add_creator_cooldown_fields (handle_normalized, analysis_cooldown_until)
     |
d4e3f2a1b098  add_auth_and_investment_tables (users, refresh_tokens, investment_offers, investments, creators.user_id)
     |
e5f4d3c2b1a0  add_social_handles_and_facebook_data (creators social columns, twitter_data + facebook_data on analyses)
```

---

## 5. API Reference

Base path: `/api/v1`

All endpoints except auth public endpoints require: `Authorization: Bearer <access_token>`

### Auth

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/auth/google` | Public | Verify Google ID token, issue JWT pair |
| POST | `/auth/refresh` | Public | Rotate refresh token |
| POST | `/auth/logout` | Public | Revoke refresh token |
| GET | `/auth/me` | Any | Current user profile |

**POST `/auth/google` request:**

```json
{
  "google_id_token": "eyJhbGciO...",
  "role": "fan"
}
```

- `role` required **only on first sign-in**. Ignored for returning users.
- Returns `{ access_token, refresh_token, expires_in, token_type, user }`

### Creators

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/creators/analyze` | Any auth | Submit channel for AI analysis |
| GET | `/creators/analysis/{id}` | Any auth | Poll analysis status + results |
| GET | `/creators/analysis/{id}/report` | Any auth | Get full underwriting report |

**POST `/creators/analyze` request:**

```json
{
  "channel_input": "@VarunMayya",
  "instagram_username": "varunmayya",
  "upcoming_video": {
    "title": "How I Built a $1M SaaS",
    "genre": "tech",
    "release_date": "2026-04-15"
  }
}
```

- Returns HTTP `429` with `cooldown_until` if channel was analyzed within the cooldown window.
- Returns existing `analysis_id` if a run is already in progress (dedup).

### Investments

| Method | Path | Auth | Description |
|---|---|---|---|
| GET | `/investments/offers` | Any auth | List active offers |
| GET | `/investments/offers/{id}` | Any auth | Get single offer |
| POST | `/investments/offers/{id}/invest` | **Fan only** | Purchase shares |
| GET | `/investments/my` | **Fan only** | My investment portfolio |

**POST `/investments/offers/{id}/invest` request:**

```json
{ "shares": 10 }
```

---

## 6. Scalability Architecture

```
                     +------------------+
                     |  Load Balancer   |  (Nginx / AWS ALB)
                     +--------+---------+
          +------------------++-----------------+
  +-------v--------+ +-------v--------+ +-------v--------+
  |  FastAPI       | |  FastAPI       | |  FastAPI       |
  |  Instance      | |  Instance      | |  Instance      |
  +-------+--------+ +-------+--------+ +-------+--------+
          +------------------++-----------------+
                  +----------++----------+
         +--------v--+  +---v----+  +--v-----------------+
         | PostgreSQL |  | Redis  |  | Task Queue         |
         | Primary +  |  |(Phase2)|  | ARQ / Celery       |
         | Replicas   |  |        |  | Worker Pool        |
         +-----------+   +--------+  +-------------------+
```

### Scaling Phases

| Phase | Trigger | What to add |
|---|---|---|
| **1 (Now)** | up to 1K req/day | FastAPI async + Postgres pool + BackgroundTasks |
| **2** | 10K+ req/day | Redis for caching analysis results + JWT blacklist |
| **3** | 50K+ req/day | Move `run_analysis` to ARQ/Celery worker pool |
| **4** | 500K+ req/day | PgBouncer, read replicas for GET endpoints, CDN for report payloads |

---

## 7. Analysis Pipeline

```
POST /creators/analyze
        |
        v (BackgroundTask)
run_analysis()
        |
        +-- collect_youtube()          -> channel stats, recent videos, shorts split
        |
        +-- [parallel]
        |   +-- collect_google_trends()
        |   +-- collect_news()
        |   +-- collect_instagram()
        |   +-- collect_social() (Apify: Twitter, TikTok, LinkedIn)
        |
        +-- llm.synthesize()           -> life events, controversy, scores, narrative
        |
        +-- compute_revenue_proxy()    -> CPM x views x monetised fraction
        |
        +-- build_forecast()           -> P10/P50/P90 views + revenue x 12 months
        |
        +-- generate_underwriting_report()  -> full investor-grade report JSON
        |
        +-- persist to creator_analyses + stamp creator.analysis_cooldown_until
```

---

## 8. Cooldown System (CIBIL-like)

Prevents a channel from being re-analyzed within a configurable window (default 90 days), similar to how a CIBIL score check locks out re-queries.

```
POST /creators/analyze  { channel_input: "@VarunMayya" }
          |
          v
normalize_channel_input()  ->  "@varunmayya"
          |
          v
SELECT creators WHERE handle_normalized = "@varunmayya"
          |
          +-- NOT FOUND
          |     -> create Creator + Analysis -> run pipeline
          |
          +-- FOUND, analysis_cooldown_until > now()
          |     -> HTTP 429 {
          |          "code": "ANALYSIS_COOLDOWN_ACTIVE",
          |          "cooldown_until": "2026-07-08T...",
          |          "cooldown_days": 90
          |        }
          |
          +-- FOUND, has pending/processing Analysis
          |     -> return existing analysis_id (no duplicate job)
          |
          +-- FOUND, cooldown expired
                -> create new Analysis -> run pipeline
                               | on completion:
                  creator.analysis_cooldown_until = now() + 90 days
```

Configure via env: `ANALYSIS_COOLDOWN_DAYS=90`

---

## 9. Getting Started

### Prerequisites

- Python 3.11+
- PostgreSQL 15+
- [UV](https://docs.astral.sh/uv/) package manager

### Install

```bash
pip install uv
uv sync
```

### Database setup

```bash
createdb fanfolio
uv run alembic upgrade head
```

### Run

```bash
# Development
uv run uvicorn app.main:app --reload

# Production
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 4
```

API docs: `http://localhost:8000/docs`

---

## 10. Environment Variables

Copy `.env.example` to `.env` and fill in values.

### Required

| Variable | Description |
|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://user:pass@host/dbname` |
| `SECRET_KEY` | JWT signing key. Generate: `python -c "import secrets; print(secrets.token_hex(32))"` |
| `YOUTUBE_API_KEY` | YouTube Data API v3 key |
| `GROQ_API_KEY` | Groq API key for LLM inference |

### Auth

| Variable | Default | Description |
|---|---|---|
| `GOOGLE_CLIENT_ID` | `""` | Enforce audience validation on Google ID tokens |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `30` | JWT access token lifetime |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `30` | Refresh token lifetime |

### Analysis

| Variable | Default | Description |
|---|---|---|
| `ANALYSIS_COOLDOWN_DAYS` | `90` | Days before a channel can be re-analyzed |

### Database Pool

| Variable | Default | Description |
|---|---|---|
| `DB_POOL_SIZE` | `10` | Base connections per process |
| `DB_MAX_OVERFLOW` | `20` | Max burst connections |
| `DB_POOL_TIMEOUT` | `30` | Seconds to wait for a free connection |
| `DB_POOL_RECYCLE` | `1800` | Recycle idle connections (seconds) |

### Optional Collectors

| Variable | Description |
|---|---|
| `APIFY_API_KEY` | Twitter/X, TikTok, LinkedIn scraping |
| `NEWS_API_KEY` | NewsAPI for sentiment signals |
| `SERPER_API_KEY` | Google search signals |
| `INSTAGRAM_ACCESS_TOKEN` | Instagram Graph API |
