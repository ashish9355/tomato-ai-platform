# Tomato admin UI

React + Vite + TypeScript + Tailwind + TanStack Query + Recharts.

- `npm install` then `npm run dev` → http://localhost:5173 (proxies `/api` to the control plane on :8001 and `/v1`, `/api/eval` to the gateway on :8000).
- Sign in with the `ADMIN_TOKEN` from `.env` (stored in `localStorage` as `tomato_admin_token`).
- `npm run build` outputs `dist/`, which `Dockerfile.web` serves through Caddy on :8080 in production.
- API contract: [`../docs/control-plane-api.md`](../docs/control-plane-api.md).
