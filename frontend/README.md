# frontend/

React 19 + Vite 7 dashboard for Genesis 2025.

```bash
npm install
npm run dev      # http://localhost:5173 (backend expected on http://localhost:8000)
npm run build    # production bundle in dist/
npm run lint
```

Set `VITE_BACKEND_HTTP` (and optionally `VITE_BACKEND_WS`) in `.env.local` to point at another backend.

Pages, routes and data flow: [docs/architecture/components.md](../docs/architecture/components.md#frontend--frontend).
