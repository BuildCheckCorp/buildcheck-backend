# buildcheck-backend

REST API, compatibility engine and store parsers of **BuildCheck** — a PC configurator
for the Russian market that checks part compatibility and compares prices from DNS,
Citilink and Regard.

Python 3.12 · FastAPI · Pydantic v2 · SQLAlchemy 2 · Alembic · PostgreSQL 16 ·
Requests + BeautifulSoup + Playwright (driving the Obscura browser over CDP) · APScheduler.
Dependencies are managed with [uv](https://docs.astral.sh/uv/): declared in
`pyproject.toml`, pinned in `uv.lock`.

One Docker image, two entrypoints:

| Command | What it does |
|---|---|
| `api` (default) | applies migrations, bootstraps data (categories, rule settings, admin, demo catalogue), starts uvicorn on :8000 |
| `parser-worker` | daily price update + runs requested by the administrator |

## Run

The system is started from the sibling repository **buildcheck-infra**:

```bash
cd ../buildcheck-infra && docker compose up --build
```

API docs of a running stack: <https://localhost/api/docs>. The exported API contract
is `buildcheck-infra/docs/openapi.json` (see "Common tasks").

## Layout

```
app/
  main.py, config.py, db.py, security.py, errors.py
  models/       ORM: users, refresh_tokens, categories, components, offers, builds,
                build_items, compat_rules, parser_runs, parser_errors, store_searches
  schemas/      Pydantic models; specs.py = typed characteristics per category
  compat/       compatibility engine: base.py, engine.py, rules/ (25 rules)
  services/     users, catalog, prices, compat, builds, recommendations, admin
  api/          routers + dependencies + rate limiter
parsers/        base.py, http.py, normalizer.py, registry.py, scheduler.py, run.py,
                obscura.py + stealth.py (the browser), snapshots.py, feed.py (price files),
                dns/, citilink/, regard/
seed/           catalog/*.json (82 demo components), reference_builds.json, load.py,
                dns_catalog.json, examples/price-import-example.csv
                (real components are added by parsers/dns/catalog_import.py, see below)
alembic/        migrations (0002_regard_replaces_ozon: drops the old Ozon offers and runs,
                offers.seller and trusted_sellers; store codes dns / citilink / regard;
                0003_store_searches: journal of per-part store searches)
scripts/        export_openapi.py, dns_collect.py (fallback DNS price collector, see below)
tests/          pytest; fixtures/ = saved HTML pages for parser tests
```

## Tests

Tests run in a container against a throwaway PostgreSQL (tmpfs); nothing is installed on
the host and the development database is never touched.

```bash
docker compose -f docker-compose.test.yml run --rm --build tests
docker compose -f docker-compose.test.yml down -v

# a subset
PYTEST_ARGS="tests/compat -q" docker compose -f docker-compose.test.yml run --rm tests
```

What is covered:

| File | Scope |
|---|---|
| `tests/compat/test_rules.py` | every rule fires / stays silent / skips on missing data; admin overrides |
| `tests/test_seed.py` | catalogue integrity, loader idempotency, **5 reference builds and the ≥ 95 % metric** |
| `tests/test_auth.py` | registration with consent, login, token rotation, logout, account deletion |
| `tests/test_catalog.py` | search, filters by brand / price / stock / characteristics, sorting, facets |
| `tests/test_configurator.py` | compatibility check, price table and totals, recommendations, response time |
| `tests/test_builds.py` | build CRUD, items, replace, privacy between users, public links |
| `tests/test_admin.py` | access control, parser queue and journal, rules, price import |
| `tests/test_health.py` | health check |
| `tests/parsers/test_parsers.py` | normalizer, three store parsers on HTML fixtures, robots.txt, rate limit, page budget, scheduler |
| `tests/parsers/test_search_queue.py` | search journal (`store_searches`) and the order of per-part searches |
| `tests/parsers/test_feed.py` | price import from CSV / YML files |
| `tests/parsers/test_snapshots.py` | unexpected store responses saved as HTML, their admin API |
| `tests/parsers/test_stealth.py` | Obscura + stealth evasions (no real browser started) |
| `tests/parsers/test_dns_catalog_import.py` | DNS characteristics → specs, the catalogue import run |
| `tests/test_regressions.py` | defects found in code review |

Parser tests never touch the network. Fixtures: `citilink/category_processory.html` is a
real page reduced to the product grid; `regard/search_ryzen_5_5600.html` and
`regard/search_nothing_found.html` are real Regard search pages (27.11) reduced to the
`__NEXT_DATA__` listing state; `dns/blocked_403.html` is a real anti-bot response;
`dns/catalog_processory.html` is synthetic (marked as such inside): it was written before
the Obscura browser got through the DNS anti-bot check.

## Configuration

Environment variables (see `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `ENVIRONMENT` | `development` | `production` makes the app refuse to start with placeholder secrets |
| `DATABASE_URL` | local PostgreSQL | SQLAlchemy URL (`postgresql+psycopg://…`) |
| `JWT_SECRET` | dev value | token signing key |
| `ACCESS_TOKEN_TTL_MINUTES` / `REFRESH_TOKEN_TTL_DAYS` | 15 / 30 | token lifetimes |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | dev values | administrator created on start |
| `AUTH_RATE_LIMIT_PER_MINUTE` | 20 | login / registration attempts per client address |
| `CORS_ORIGINS` | localhost + desktop | comma-separated allowed origins |
| `SEED_ON_START` | `true` | load the demo catalogue |
| `PARSER_RESPECT_ROBOTS` | `false` | obey robots.txt (off: the stores' robots.txt close search pages, e.g. Regard `Disallow: *?search=*`) |
| `PARSER_DELAY_SECONDS` | 3 | pause between requests to one site |
| `PARSER_TIMEOUT_SECONDS` | 20 | page load timeout |
| `PARSER_MAX_PAGES_PER_RUN` | 0 | page budget of one store update; 0 = no limit (the whole catalogue every night), a positive cap makes the next run continue with the parts searched longest ago |
| `PARSER_USE_BROWSER` | `true` | render JS-driven stores in Obscura (with stealth evasions); off = plain HTTP (Regard always uses plain HTTP) |
| `PARSER_OBSCURA_PATH` | `obscura` | Obscura binary the parser starts for each run (shipped in the image) |
| `PARSER_CDP_URL` | empty | connect to an already running Obscura instead of starting one |
| `PARSER_USER_AGENT` | empty | User-Agent override |
| `PARSER_SCHEDULE_HOUR` / `_MINUTE` / `PARSER_TIMEZONE` | 4 / 0 / Europe/Moscow | daily update |
| `PARSER_SNAPSHOT_DIR` | empty (compose: `/data/snapshots`) | unexpected store responses (429, captcha, anti-bot page, unparsable page) saved as HTML for the admin panel; empty = off |
| `CATALOG_IMPORT_PAGES` | 3 | DNS listing pages per section for the catalogue import from the admin panel |

## Common tasks

```bash
# manual price update (inside the running stack)
docker compose -f ../buildcheck-infra/docker-compose.yml exec parser-worker python -m parsers.run citilink

# new migration after changing models (uses the test stack's database)
docker compose -f docker-compose.test.yml run --rm tests \
  "alembic upgrade head && alembic revision --autogenerate -m 'describe change'"

# export the OpenAPI contract for the frontend
docker run --rm -v "$PWD":/srv -w /srv --entrypoint python buildcheck-backend:latest \
  -m scripts.export_openapi > ../buildcheck-infra/docs/openapi.json

# lint
docker compose -f docker-compose.test.yml run --rm tests "ruff check ."
```

### Dependencies

```bash
uv add <package>            # runtime dependency (updates pyproject.toml and uv.lock)
uv add --group dev <package>
uv lock --upgrade           # move every pin to the newest allowed version
uv sync                     # local .venv with runtime + dev dependencies (editor, ruff)
```

The Docker image installs with `uv sync --locked`: a build fails if `uv.lock` does not
match `pyproject.toml`, so commit both. `uv.lock` is generated — never edit it by hand.
The `collector` group holds what the host-side DNS collector (`scripts/dns_collect.py`)
needs: `uv sync --only-group collector`.

## Extending

**A compatibility rule** — subclass `BaseRule` in `app/compat/rules/`, set `code`,
`description` (Russian, shown in the admin panel), `default_severity`, optional
`default_params`, implement `check(ctx, params) -> list[Finding]`, append the class to
`ALL_RULES`, add a case to `tests/compat/test_rules.py` (a test fails if a rule has no
case). Its settings row is created on the next start.

**A store** — add a package under `parsers/` with a `BaseParser` subclass (`store`,
`title`, `start_urls()`, `parse()`), register it in `parsers/registry.py`, add the store
code to `STORES` in `app/models/catalog.py` and to the CHECK constraints (migration).
The pipeline, journal, scheduler and admin panel pick it up without other changes.

**A component category or characteristic** — extend `app/schemas/specs.py`; the seed
loader validates the catalogue against it.

## Price import from files

`parsers/feed.py` (`FeedImporter`) loads a store's prices from a CSV or YML file through
the same normalize → save pipeline as the parsers; the run appears in the journal with
trigger `import`. A fallback for a store whose parser gets blocked: a price list obtained
legitimately, or the CSV of `scripts/dns_collect.py` (see "DNS prices"). Admin API: `POST /api/admin/prices/import` (multipart:
`store`, `file`, up to 10 MB). CLI: `python -m parsers.feed <store> <file>`. Format details
are in the module docstring; an example is `seed/examples/price-import-example.csv`.

## DNS prices

DNS answers automated clients with a 401 anti-bot challenge. The parser passes it: the
page is rendered in Obscura with the playwright-stealth evasions (`parsers/stealth.py`),
and the nightly update gets real DNS prices like for the other stores. If DNS starts
blocking that browser, the run ends `failed` with the reason in the journal and the last
saved prices stay. The fallback is the host-side collector: it opens an ordinary visible
Chromium window on your own computer (pass a check yourself if DNS shows one), walks the
DNS category listings at ≥ 3 s per page and writes a CSV for the price import above.

```bash
uv sync --only-group collector
uv run --no-sync python -m scripts.dns_collect --install-browser   # once: Chromium into .browsers
uv run --no-sync python -m scripts.dns_collect --pages 2           # -> collected/dns-<date>.csv
#   --only processory videokarty: some categories; --delay N: seconds between pages (>= 3)
```

Upload the file in the admin panel (Управление → Обновление цен → Загрузка цен из файла,
store DNS) or run `python -m parsers.feed dns <file>`.

## Catalogue import from DNS

The price parsers only price the components already in the catalogue. New components
come from `parsers/dns/catalog_import.py`, two ways:

**Into a file**, loaded into any database later. `collect` writes `seed/dns_catalog.json`
(the seed catalogue format plus `color`, `variant_group`, DNS `title` and `url`); `load`
puts into the database the entries it does not have yet.

```bash
# collect on the host: the repository is mounted, the file lands in seed/
docker run --rm -v "$PWD":/srv -w /srv --entrypoint python buildcheck-backend:latest \
  -m parsers.dns.catalog_import collect           # 3 listing pages per DNS section
#   --pages 0 = every page (≈ 9 000 products, many hours); --category gpu (repeatable); --limit N
#   --refresh: open again what the file holds or skipped (after a mapping fix) and rewrite it
docker compose -f ../buildcheck-infra/docker-compose.yml exec -T parser-worker \
  python -m parsers.dns.catalog_import load --dry-run   # what would be added, no writes
docker compose -f ../buildcheck-infra/docker-compose.yml exec -T parser-worker \
  python -m parsers.dns.catalog_import load
```

**Straight into the database** from the admin panel: `POST /api/admin/catalog/import`
queues a run with trigger `catalog`; the parser worker collects
`CATALOG_IMPORT_PAGES` (default 3) listing pages per DNS section, loads the new products
and records the count and the skipped products with reasons in the run journal.

Both walk the DNS listings of the eight categories (coolers include AIO, storage includes
M.2, 2.5" SSD and 3.5" HDD), popular first. For each product the full characteristics page
is read and mapped onto `app/schemas/specs.py` (`parsers/dns/specs.py`); a product missing
a field the compatibility rules need is skipped with the reason, never filled with a
guess (the one exception: a GPU without "Потребляемая мощность" gets its chip's
reference board power from NVIDIA / AMD). The file is saved after every product, and a repeated run skips what the file
already holds (and, for the database import, every product with a DNS offer), so after new
hardware comes out only new products are opened. Colour versions of one product are
separate components sharing `variant_group` in the file. Added components are real
(`is_demo=false`) and get their DNS price at once.

## Parser rules

- every run searches the whole catalogue, one search per component, never searched and
  longest-ago searched parts first (`PARSER_MAX_PAGES_PER_RUN=0`; a positive value caps a
  run and the next one continues from there); the stores run in parallel, one thread each,
  and a store never has two runs at once;
- at most one request per `PARSER_DELAY_SECONDS` to a site; robots.txt is ignored unless
  `PARSER_RESPECT_ROBOTS=true`;
- HTTP 429 is honoured: pause (`Retry-After`, default 30 s), longer interval, one retry;
- only price, availability and link are stored — no descriptions, no images;
- only new items are taken: `Normalizer.normalize` skips an offer marked as not new
  ("товар не новый") for every store and for file imports;
- DNS and Citilink (`parsers/dns/`, `parsers/citilink/`): pages rendered in Obscura,
  one search per catalogue component (DNS `/search/?q=`, Citilink `/search/?text=`), the
  first results page only; with `PARSER_RESPECT_ROBOTS=true` DNS walks its category
  listings instead (its robots.txt closes `/search/`);
- Regard (`parsers/regard/parser.py`, plain HTTP, no browser): one search per catalogue
  component (`https://www.regard.ru/catalog?search=<brand model>`), stalest prices first;
  products are read from the Next.js state `<script id="__NEXT_DATA__">`
  (`props.initialState.listing.data[*].pages[*].data`: `title`, `vendor`, `vendorcode`,
  `price`, `show_flag` = 1 in stock); composite part numbers (`A/B`, `X(BOX/CBX)`) are split
  by `vendor_codes()`; products without a price (archived) and "уценка" / "б/у" titles are
  skipped; a search that finds nothing is not an error;
- a store that blocks the parser gets a `failed` run with the reason in `parser_errors`,
  and its last saved prices stay.
