# Spotter Fuel Route Planner

A Django API and interactive map that plan a U.S. road trip, choose fuel stops, and estimate what you’ll spend. The vehicle gets **10 mpg** and can travel **500 miles** on a full **50-gallon** tank.

## Start from a fresh clone

Install and start Docker with the Compose plugin. Open a terminal in the cloned repository. The first build needs internet access to pull images and install dependencies inside Docker.

**macOS or Linux**

```sh
./run.sh start
```

**Windows PowerShell**

```powershell
docker compose up -d --build --wait
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) and click **Plan trip**. The prefilled Chicago → Salt Lake City trip should show **1,400 mi**, **4 fuel stops**, and **$299.33** in purchases with a full starting tank.

The first startup runs Django migrations and loads sample fuel stations and prices into SQLite before the app becomes ready. The default **Fixture mode** works without a `.env` file, host Python installation, API key, or Spotter CSV. It supports the three synthetic routes below. The route preview and fuel-stop details work without loading the optional basemap.

| Fixture route with a full tank | Distance | Fuel stops | Cash spent at pumps |
| --- | ---: | ---: | ---: |
| Chicago, IL → Salt Lake City, UT | 1,400 mi | 4 | $299.33 |
| Chicago, IL → Milwaukee, WI | 93 mi | 0 | $0.00 |
| Chicago, IL → Des Moines, IA | 300 mi | 0 | $0.00 |

## Route with Spotter’s fuel-price CSV

1. Create `data/local/` if needed. Copy the assessment attachment `fuel-prices-for-be-assessment.csv` into that directory and name it `fuel-prices.csv`. The final path from the repo root is `data/local/fuel-prices.csv`.
2. Copy `.env.example` to `.env` if you don’t already have one. Set `SPOTTER_MODE=live` in `.env` and leave `SPOTTER_PORT=8000` unless you need a different port.
3. Run `./run.sh restart` on macOS or Linux, or `docker compose up -d --build --wait --force-recreate web` in PowerShell. Startup creates the live database and imports the CSV using the bundled station coordinates. If you replace the CSV later, rerun this step to pick up the changes.
4. Reload [the planner](http://127.0.0.1:8000), check for the **Live routing** badge, and plan Chicago, IL → Salt Lake City, UT. With the supplied CSV, the verified result was **1,405.52 mi**, **4 fuel stops**, and **$289.46** in fuel purchases. Atlanta, GA → Dallas, TX is another verified example.

To return to the sample routes, change `SPOTTER_MODE` to `fixture` in `.env` and rerun the startup command from step 3.

The importer groups U.S. prices by OPIS station ID and uses the median of distinct quotes because the CSV does not timestamp prices. The bundled coordinates match **1,419 of 6,626** U.S. station IDs in the supplied file. Live plans depend on road connectivity and priced-station coverage. A trip that can’t be completed with the available stations returns `422 FUEL_PLAN_UNAVAILABLE`. [Station coordinate sources and matching method](data/station-coordinates-chain.md)

Live routing uses the public [FOSSGIS OSRM router](https://routing.openstreetmap.de/about.html) for low-volume review. Workers share a one-request-per-second limit. The endpoint uses a generic car profile. Set `SPOTTER_OSRM_URL` to use a dedicated compatible routing instance. To override the bundled station coordinates, place a reviewed CSV in `data/local/coordinates.csv`, set `SPOTTER_COORDINATES_FILE=/data/local/coordinates.csv`, and rerun step 3. Use the [fixture coordinate CSV](tests/fixtures/coordinates.csv) as the format reference.

## Try the API

Import the [Postman collection](docs/spotter.postman_collection.json). Its `baseUrl` defaults to `http://127.0.0.1:8000`. Update it if you changed the port. Run **Readiness** first, then **Multi-stop route**. The [OpenAPI contract](docs/openapi.yaml) documents all fields and error codes.

| Endpoint | What it returns |
| --- | --- |
| `GET /healthz` | HTTP 200 and `{"status":"ready"}` once the catalog is available |
| `GET /api/v1/places?q=Springfield%2C%20Ill` | Up to eight ranked city suggestions from the local geography files |
| `POST /api/v1/trip-plans` | A route, fuel purchases, cost, and routing diagnostics |

```sh
curl --fail --silent --show-error http://127.0.0.1:8000/api/v1/trip-plans \
  -H 'Content-Type: application/json' \
  -d '{"origin":"Chicago, IL","destination":"Salt Lake City, UT","starting_fuel_gallons":50}'
```

| Request field | Accepted value |
| --- | --- |
| `origin`, `destination` | U.S. city with an optional state or a WGS84 coordinate object such as `{"latitude":41.8781,"longitude":-87.6298}` |
| `starting_fuel_gallons` | Optional number from 0 to 50. Defaults to 50. |
| `starting_fuel_price_per_gallon_usd` | Optional nonnegative decimal string such as `"3.20"`. Values the fuel consumed from the starting tank. |

The response includes `map` GeoJSON, `route.legs`, `fuel_stops`, and `fuel.fuel_purchase_cost_usd`. The purchase cost counts cash spent at fuel stops. When you supply a starting fuel price, `fuel.trip_fuel_cost_usd` also includes the value of starting fuel consumed. A direct trip can burn fuel while spending $0 at pumps.

In the web planner, start typing a city or enter latitude and longitude directly. Use the arrow keys and Enter to select a suggestion. **Suggested trips** includes sample drives and recent successful city pairs from the current tab.

## Tests and walkthrough

Run the deterministic suite in Docker. It uses sample data and an in-memory database, so it works without the original CSV or calls to the public router.

```sh
./run.sh test
```

In PowerShell, run the equivalent command:

```powershell
docker compose run --rm --build --no-deps -e SPOTTER_MODE=fixture -e SPOTTER_REDIS_URL= -e SPOTTER_DB=:memory: web python manage.py test
```

1. Run **Multi-stop route** in Postman and open the same route on the map. Compare purchase order, gallons, and total spend.
2. Run **Direct route** to see why a trip can consume fuel without stopping at a pump.
3. In fixture mode, run **Empty tank at an origin station**. The first purchase is at mile zero and the two purchases total **$80**. Run **Empty tank away from a station** to see `422 FUEL_PLAN_UNAVAILABLE`.
4. In live mode, send **Multi-stop route** twice. Inspect `search.routing_calls` and `X-Plan-Cache`. A cold multi-stop plan uses at most three routing calls. A cache hit uses zero.

## Docker commands and troubleshooting

| Task | macOS or Linux | Windows PowerShell |
| --- | --- | --- |
| Start and wait for readiness | `./run.sh start` | `docker compose up -d --build --wait` |
| Stop while keeping the database | `./run.sh stop` | `docker compose stop` |
| Rebuild and restart | `./run.sh restart` | `docker compose up -d --build --wait --force-recreate` |
| Show service status | `./run.sh status` | `docker compose ps --all` |
| Follow startup and request logs | `./run.sh logs` | `docker compose logs -f` |

- **Port already in use** — Set `SPOTTER_PORT=8001` in `.env`, start again, and use port 8001 in the browser and API client.
- **Live startup fails** — Check the web logs. Verify that the CSV is named `fuel-prices.csv`, is under `data/local/`, and is readable by the container.
- **Fixture mode rejects a different city pair** — Try one of the three sample routes or switch to live routing.

## How it works

1. Resolve endpoints from the bundled Census place index or validate U.S. coordinates. [Geography data sources](data/geography/README.md)
2. Get a base route. When fuel stops are needed, shortlist up to 40 eligible stations near the route and request a directed distance matrix.
3. Optimize purchase cost on the resulting graph, including fractional purchases and tank limits. Request the final road geometry and replay fuel usage against the returned legs before returning the itinerary. Cost minimization is scoped to the stations and edges in the graph.
4. Cache the encoded response in the Gunicorn worker and in shared Redis. A cold direct live trip between distinct endpoints uses one routing call. A cold multi-stop trip uses at most three. The `search.routing_calls` counter covers routing calls and excludes browser basemap tiles. [Benchmark results and workload limits](docs/PERFORMANCE.md)

SQLite stores the imported catalog in a Docker-managed volume. Fixture and live modes use separate database files. Stopping or restarting preserves the volume. Startup refreshes the catalog when the input version changes. The original CSV and `.env` stay local and are excluded from Git. Redis caches trip responses for up to 10 minutes in memory. It does not serve as a persistent trip history. The optional basemap uses [OpenFreeMap](https://openfreemap.org/) with OpenStreetMap attribution.
