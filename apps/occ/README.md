# AeroNexus console (`apps/occ`)

The operations console: one screen that says what is at risk today, what the engine proposes, why, and what it
costs — then the pages behind it (Flights & resources, Runs, Parameters, Cases & benchmarks, Data, How it works).
Next.js 16 (App Router), React 19, Tailwind CSS, Radix primitives and d3-geo. See the [technical guide](../../docs/ARCHITECTURE.md) for the product data flow.

## Run it

Use Node.js 22.12 or later on the Node 22 release line, or Node.js 24.

```bash
# engine (from the repo root)
.venv/Scripts/python -m uvicorn aeronexus_api.main:app --port 8000

# console
cd apps/occ
npm ci
npm run dev          # http://localhost:3000, /api proxied to the engine on :8000
```

With no `NEXT_PUBLIC_API_URL`, `next.config.ts` rewrites `/api/*` to `API_PROXY_TARGET` (default
`http://127.0.0.1:8000`). With it set, the browser calls the engine directly (production).

When the engine is unreachable the console answers read-only calls from `public/static-runs` (copied from
`data/static-runs` before `dev` and `build` by `scripts/sync-static.mjs`) and says so everywhere: a persistent
demo pill, a banner, and a "Demo result" tag on every result. `python scripts/precompute_demo.py` regenerates the
bundle in deterministic mode; `python scripts/check_static_parity.py` proves it matches the engine.

## Environment

| variable | where | meaning |
|---|---|---|
| `NEXT_PUBLIC_API_URL` | Vercel | the engine's base URL, no trailing slash |
| `API_PROXY_TARGET` | local, optional | where `/api` proxies in development |

A hosted legacy engine configured with AERONEXUS_WRITE_KEY rejects unauthenticated writes. Keep that key server-side. The browser console uses read-only access to protected data and configuration.

## Checks

```bash
npm run verify       # typecheck, lint, unit tests (vitest)
npm run test:e2e     # playwright, desktop and phone projects (see e2e/console.spec.ts for the two modes)
npm run shots        # screenshots at 1440 / 1024 / 768 / 390 into .shots/
node scripts/pages.mjs http://localhost:3000 1440   # every page at one width
npm run api:types    # regenerate src/lib/api.types.ts from openapi.json (after python scripts/export_openapi.py)
node scripts/build-geo.mjs   # rebuild public/geo/south-asia.json (boundaries as depicted by the Government of India)
node scripts/map-shot.mjs    # screenshot the network map panel
node scripts/build-icons.mjs # re-render the PNG app icons from public/icons/*.svg
node scripts/pwa-check.mjs <url>   # Chromium's installability verdict for a deployed console
```

## Installing on a phone

The console is a PWA: `public/manifest.webmanifest`, PNG icons (Android Chrome ignores SVG manifest icons, iOS
ignores SVG touch icons — keep the PNGs), and a service worker generated from `src/sw/sw.js` by
`scripts/sync-static.mjs` on every dev and build (`public/sw.js` is not committed). It precaches every page shell,
its scripts and fonts, the icons, the map and the whole demo bundle, so the installed app opens and shows the demo day
with no network. Install needs HTTPS (the Vercel URL, not a LAN IP): Android Chrome shows "Install app" in the
Pages sheet and in the browser menu; on iPhone use Share → Add to Home Screen.

The map's land comes from Natural Earth's *India point-of-view* dataset (`admin_0_countries_ind`), so the external
boundary is the one the Survey of India publishes — the whole of Jammu & Kashmir and Ladakh, Aksai Chin, Arunachal
Pradesh. Never rebuild it from the default `admin_0_countries` file.

The e2e static suite expects a console whose engine is unreachable, so it is deterministic:

```bash
NEXT_PUBLIC_API_URL=http://127.0.0.1:9 npx next build && npx next start --port 3100
BASE_URL=http://localhost:3100 npx playwright test
```

Set `ENGINE_URL` to run the engine suite against a console proxying to a live engine instead.

## Layout of the code

```
src/app/(console)/           routes: /, /flights, /runs, /parameters, /cases, /data, /how-it-works
src/components/shell/        top bar, day switcher, clock control, engine status, phone tab bar
src/components/ops/          the operations screen: headline, KPIs, at-risk list, decisions trail
src/components/board/        the rotations board
src/components/map/          the night map
src/components/plans/        baseline card, plan cards, chain, expanded details, what changed
src/components/disruptions/  chips, the add-disruption sheet
src/components/ui/           the kit: button, panel, pill, overlays, controls, table
src/lib/                     api.ts (typed by api.types.ts), query keys, glossary, diff, format, url state
src/hooks/                   useDay (URL-synced day and decision time), useEngine, useTimeline, useIsPhone
```
