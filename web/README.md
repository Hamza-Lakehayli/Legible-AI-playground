# Web — Next.js control plane

The web app renders marketing pages, signs users in, and issues live Playground
run tokens. Dashboard → Runs reads recorded workspace runs. The dashboard's
Approvals and Billing pages are roadmap surfaces; approve live actions in the
Playground. Server Components read data through server-only modules in `lib/data`.

## Commands

```bash
pnpm install --frozen-lockfile
pnpm dev            # http://localhost:3000
pnpm build          # production build (Cache Components enabled)
pnpm lint

pnpm db:generate    # drizzle-kit generate (after editing lib/db/schema.ts)
pnpm db:migrate     # apply migrations (needs DATABASE_URL)
pnpm db:seed        # seed offerings from lib/content (needs DATABASE_URL)
```

## Layout

```
app/
  (marketing)/       public pages — static/partially prerendered
    page.tsx           home
    offerings/         index + [slug] (generateStaticParams + tags)
    pricing/           plans + current-plan island in Suspense
    about/
    playground/        governed-agent client console; later demos follow
    login/ register/
  api/
    playground/token/  workspace-checked short-lived Ed25519 run token
    auth/
  dashboard/         (M4)
lib/
  data/              server-only queries ('use cache' + cacheTag)
  db/                Drizzle schema (pgSchema "web") + lazy client
  content/           seed content for offerings
  env.ts             zod-validated environment
  cache-tags.ts      tag design (ADR 7)
components/
  ui/                buttons, badges, layout primitives (brief §5)
  marketing/         header, footer, console preview, home sections
scripts/
  seed.ts
drizzle/             generated migrations
```

## Notes

- `cacheComponents: true` — cached data must be declared with `use cache`
  and an explicit `cacheLife`; `await params` stays inside `<Suspense>`.
- With no `DATABASE_URL`, `lib/data` falls back to seed content so the site
  renders before Postgres exists. Set the URL, then run migrate + seed.
- Design tokens live in `app/globals.css` and mirror
  `docs/ai-showcase-design-brief-v2.md`.
## Live Playground setup

1. Copy `.env.example` to `.env.local`. Generate a unique `AUTH_SECRET` for this
   web deployment, set `DATABASE_URL`, and apply both sets of migrations.
2. Set `NEXT_PUBLIC_RUNTIME_URL` to the browser-reachable FastAPI origin
   (for example `http://localhost:8000`). Set the runtime's `ALLOWED_ORIGIN` to
   the exact origin of **this web app** (for example `http://localhost:3000`).
   Match scheme, host and port; rebuild the web app after changing the public URL.
3. Set `RUNTIME_TOKEN_PRIVATE_KEY` to the Ed25519 PKCS#8 PEM. Keep it only on the
   web server. The runtime needs the matching raw `RUNTIME_TOKEN_PUBLIC_KEY`,
   its database URL, and its own `NVIDIA_API_KEY`.
4. Set `PLAYGROUND_LIVE_RUNS_ENABLED=true` and sign in. The token route issues
   five-minute workspace-scoped tokens for starts, streams and approvals.
   The Code tab restores source with an author-only `GET /runs/{id}/source`.

### Run creation and recovery

Clicking **Run workflow** captures the graph and input immediately. Switching
workflows is disabled while creation is pending. The browser records a creation
UUID and timestamp before posting the request; it sends nothing if it cannot
write that pointer. Run recovery storage contains only IDs and timestamps; the
request body and bearer token stay out of browser storage.

After a reload or lost response, the browser uses a read-only lookup for up to
30 seconds. If no run can be recovered, it offers **Dismiss saved run** and
directs the user to check **Dashboard → Runs** before starting another. The
browser does not automatically repeat creation. Explicit quota or capacity
rejections clear the pending pointer.

### Authentication limits

Each operation has independent ten-minute PostgreSQL windows shared across web
instances. Login permits 10 attempts per normalized email and 300 globally;
registration permits 5 per normalized email and 100 globally; token issuance
permits 30 per authenticated user and 600 globally. Email counters use an HMAC
derived from `AUTH_SECRET`. Keep that secret consistent across instances. The
app does not use forwarded IP headers as identities.

Denied credential checks use the ordinary invalid-login flow. Registration
returns a generic temporary error. Token issuance returns `429` and
`Retry-After` at capacity or `503` if the database limiter is unavailable.
Hosting-edge limits are a separate control for traffic that has not reached the
application; these limits do not configure them.

Generate a paired Ed25519 key with the installed runtime dependencies and copy
the values directly into the corresponding local environment files:
  ```powershell
  Set-Location runtime
  python -c "import base64; from cryptography.hazmat.primitives import serialization; from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey; k=Ed25519PrivateKey.generate(); p=k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode().replace('\n','\\n'); q=base64.urlsafe_b64encode(k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode().rstrip('='); print('RUNTIME_TOKEN_PRIVATE_KEY='+p); print('RUNTIME_TOKEN_PUBLIC_KEY='+q)"
  ```

## Database integration checks

Use a disposable PostgreSQL 16 database named `legible_test`. In both services
set `DATABASE_URL` to that database, never to staging or production. Run
`python migrate.py` from `runtime/`, then `pnpm db:migrate` from `web/`.
From `web/`, set `REQUIRE_TEST_DATABASE=1` and run `pnpm test`. From `runtime/`,
set `LEGIBLE_TEST_DATABASE_URL` to the same disposable URL and run
`python -m pytest tests -q`. CI runs both suites without database skips.
For the browser run-recovery fixture, build with
`NEXT_PUBLIC_RUNTIME_URL=http://127.0.0.1:3001`, run `pnpm start --port 3001`,
and use `scripts/verify-review-run-recovery.mjs` with Playwright. It uses mocked
runtime requests. For auth checks, use disposable accounts and a local signing
key, and point the web app at the same `legible_test` database.
