# Genesis 2025 documentation

Start here. Each page covers one topic and points to the code it describes.

| If you want to… | Read |
|---|---|
| Run the platform | [guides/getting-started.md](guides/getting-started.md) |
| Load or regenerate the market dataset | [guides/data.md](guides/data.md) |
| Change code, run tests, add an endpoint | [guides/development.md](guides/development.md) |
| Understand how the pieces fit together | [architecture/overview.md](architecture/overview.md) |
| Work on the FastAPI backend | [architecture/backend.md](architecture/backend.md) |
| Work on the C++ engine, the ingestor, the model or the UI | [architecture/components.md](architecture/components.md) |
| Look up an endpoint or WebSocket message | [reference/api.md](reference/api.md) |
| Look up an environment variable | [reference/configuration.md](reference/configuration.md) |
| Look up a table, the CSV layout or a gRPC message | [reference/data-model.md](reference/data-model.md) |
| See what's broken and what's being fixed | [FIX_PLAN.md](FIX_PLAN.md) |
| Read the earlier project write-ups | [archive/](archive/README.md) |

## Status in one paragraph

The platform runs end to end: replay from TimescaleDB or a CSV, a live Binance feed, Python and C++ analytics,
DeepLOB predictions, four paper-trading strategies and a React UI. The scrambled dataset columns were fixed and the model
was retrained in December 2026, but the model is only slightly better than always predicting "neutral", and the strategies
are paper-traded without fees. Read the [fix plan](FIX_PLAN.md) before trusting any number the platform shows.

## Keeping these docs current

- When you change behaviour, update the page that describes it in the same commit.
- When you add, remove or rename a route, update [reference/api.md](reference/api.md).
- When you add an environment variable, add it to [reference/configuration.md](reference/configuration.md) and `backend/.env.example`.
- Don't add new numbered or dated write-ups to `docs/`. Update the topic page instead, and record the reasons in the commit message or PR.
- When you find a bug, add it to [FIX_PLAN.md](FIX_PLAN.md). When you fix one, cross it out there.
