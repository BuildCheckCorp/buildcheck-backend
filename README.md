# buildcheck-backend

REST API and price parsers of **BuildCheck**, a PC configurator for the Russian market
(compatibility checks + price comparison across DNS, Citilink and Ozon).

Python 3.12 · FastAPI · Pydantic v2 · SQLAlchemy 2 · Alembic · PostgreSQL 16.

One Docker image, two entrypoints: `api` (default) and `parser-worker`.

## Run

The whole system is started from the sibling repository `buildcheck-infra`
(`docker compose up --build`). See its README.

## Tests

```bash
docker compose -f docker-compose.test.yml run --rm --build tests
docker compose -f docker-compose.test.yml down -v
```

Tests run inside a container against a throwaway PostgreSQL; nothing is installed on the host.

Full documentation is added as the project grows (see `buildcheck-infra/docs`).
