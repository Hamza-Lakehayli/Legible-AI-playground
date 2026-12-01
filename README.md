# AI Showcase Platform

A SaaS-style site presenting AI engineering work — agents, governed agents,
multi-agent systems, MCP servers, skills, automations, and consulting — with
accounts, a free tier, a data-heavy dashboard, and a playground where visitors
run live demos on a free-tier NVIDIA-hosted model.

**Status:** M0–M2 are complete. M3 (governed-agent runtime and approval flow)
is implemented; live end-to-end runs require the runtime URL, Ed25519 token
keys, and an NVIDIA API key to be configured. See `docs/` for the full spec
and visual design brief.

## Structure

```
e-commerce/
  web/        Next.js 16 app — control plane (pages, auth, billing, dashboard)
  runtime/    Python FastAPI service — data plane (agents, policies, SSE runs)
  docs/       Project spec + visual design brief (source of truth)
  scripts/    → lives in web/scripts (seed)
```

One Postgres database, two schemas with one writer each: `web` (Next.js) and
`runtime` (FastAPI). The browser talks to Next.js for pages and billing, and
straight to the runtime for streamed runs using a short-lived signed token.

## Prerequisites

- Node 22 and pnpm 12.11.2 (pinned in `web/package.json`)
- Python 3.13
- Postgres for sign-in, workspace data, and live runtime runs

## Running the web app

```bash
cd web
pnpm install --frozen-lockfile
cp .env.example .env.local
node -e "require('node:fs').appendFileSync('.env.local', '\nAUTH_SECRET=' + require('node:crypto').randomBytes(32).toString('base64url') + '\n')"
pnpm dev                      # http://localhost:3000
```

Generate a unique local Auth.js secret once, as shown above. The public site
uses seed content without Postgres; live Playground runs are disabled in the
template. For sign-in and workspace data, set `DATABASE_URL` and migrate.
For live runs, configure both the web app and the runtime, then set
`PLAYGROUND_LIVE_RUNS_ENABLED=true` in the web app. See [web setup](web/README.md)
and [runtime setup](runtime/README.md).

Database setup:

```bash
pnpm db:generate   # generate drizzle migrations (already generated)
pnpm db:migrate    # create web schema + tables
pnpm db:seed       # seed offerings from lib/content
```

Production build: `pnpm build && pnpm start`.

## Running the runtime

```bash
cd runtime
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt   # Windows
.venv\Scripts\python -m pytest tests -q         # tests
.venv\Scripts\uvicorn app.main:app --reload --port 8000
```

Health check: `curl http://localhost:8000/healthz`.
Migrations (once `DATABASE_URL` is set): `.venv\Scripts\python migrate.py`.

## Environment

- Web: copy `web/.env.example` → `web/.env.local` (Postgres, Auth, Polar sandbox keys later).
- Runtime: copy `runtime/.env.example` → `runtime/.env` (model key, token public key).

Secrets never go in `NEXT_PUBLIC_*` variables, in chat, or in git.

## Stack

| Layer | Choice |
| --- | --- |
| Web framework | Next.js 16 (App Router, Cache Components) + TypeScript |
| UI | Tailwind CSS 4, Lucide icons, shadcn-compatible tokens |
| Runtime | Python + FastAPI |
| Model | NVIDIA NIM hosted endpoint (OpenAI-compatible), free tier |
| Database | PostgreSQL (Neon) + Drizzle ORM (web) / asyncpg (runtime) |
| Auth | Auth.js (NextAuth v5), credentials + JWT sessions |
| Billing | Polar (merchant of record), sandbox mode — Stripe is unavailable in Morocco |
| Streaming | Server-Sent Events with resumable sequence numbers |

## Milestones

- [x] **M0** Setup: repo layout, Next.js + Tailwind, FastAPI skeleton, Drizzle + runtime migrations, env validation
- [x] **M1** Marketing site: home, offerings (static + partial prerender), pricing, about, SEO, OG images
- [x] **M2** Auth and workspace (Auth.js, protected routes, tenant-scoped data layer)
- [x] **M3** Runtime + governed-agent demo — implementation in place; configure model/token keys and validate against a live NVIDIA run
- [ ] **M4** Dashboard (overview, runs, run detail, approvals)
- [ ] **M5** Quotas and replay mode
- [ ] **M6** Billing (Polar sandbox subscriptions, webhooks, entitlements)
- [ ] **M7** Remaining demos (MCP explorer, agent builder, multi-agent, skills, automations)
- [ ] **M8** Polish, accessibility, deploy, demo script
