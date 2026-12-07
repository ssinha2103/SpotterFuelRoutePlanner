# Trip plan performance

## Warm-response benchmark

Start the application and run the benchmark from the repository root. It uses the Python standard library and targets the local Compose service by default.

```bash
python3 scripts/benchmark.py --requests 200 --concurrency 8 --compare-identity
```

Use `--base-url`, `--origin`, and `--destination` to select a different instance or known itinerary. Use `--encoding gzip` or `--encoding identity` for a single variant. The default itinerary is Chicago, IL to Salt Lake City, UT and is supported in both application modes. Use an instance you control and choose a modest concurrency during a shared demo.

Use `--rate 500` to pace the aggregate starts. The benchmark reports the offered rate it actually achieved. When clients fall behind, they resume without sending a catch-up burst.

For each variant, the benchmark sends two untimed preflight requests. A cold first request can compute a plan. The second must succeed with zero routing calls. Concurrent clients then open one HTTP connection each and send sequential requests over it whenever the server permits reuse. The benchmark reports observed response encoding and reuse, including when a server serves identity despite a gzip request.

Latency covers sending the local HTTP request through receiving the entire encoded body. It excludes intentional connection pre-opening, preflight, JSON parsing, decompression, and statistics. Percentiles use nearest rank for successful responses, so p99 is the maximum in a run with fewer than 100 successes. Throughput is HTTP 200 responses divided by the timed wall clock. All HTTP statuses and transport failures are counted. The first timed response from each client is sampled for routing calls after the run.

The same inputs repeat throughout the run, so these results characterize cache-hit HTTP serving for that plan. They do not measure the latency of an uncached plan, a distribution of search inputs, browser rendering, or the number of active users a deployment could support. The reported encoded byte count covers the HTTP body. It excludes headers and transport framing.

## Baseline

December 7, 2026. Local Docker service in live mode, Django development WSGI server, CPython 3.13.18 on aarch64, Docker server 29.10.1 and Mac17,9 with 18 logical CPUs on macOS 27.2.1. The measured route request was Chicago, IL to Salt Lake City, UT with the default fueling assumptions. Each row is one short run of 60 timed requests across six clients. Treat variation across these adjacent small runs as measurement noise.

| Requested | Served | HTTP 200/s | p50 ms | p95 ms | p99 ms | Max ms | Mean body bytes |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| gzip | identity | 149.3 | 37.20 | 58.34 | 62.09 | 62.09 | 330,751 |
| identity | identity | 131.9 | 41.57 | 73.04 | 102.46 | 102.46 | 330,751 |

Both runs returned 60 successful responses, no transport errors, and 54 reused sockets out of 54 eligible requests. Untimed preflight and each client's sampled timed request reported zero routing calls.

## Optimized results

Same live itinerary and local Docker host. The stack used four Gunicorn workers, eight threads per worker, and shared Redis. Commands used the default route and local URL with the request counts and concurrency below. The 60-request rows used `--compare-identity`. Each run completed without HTTP or transport errors, reused every eligible connection, and reported zero routing calls in the sampled timed responses.

| Timed requests | Clients | Served | HTTP 200/s | p50 ms | p95 ms | p99 ms | Max ms | Mean body bytes |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 60 | 6 | gzip | 1,910.2 | 2.31 | 3.72 | 17.30 | 17.30 | 95,215 |
| 60 | 6 | identity | 1,090.3 | 5.28 | 6.98 | 9.35 | 9.35 | 304,580 |
| 100,000 | 8 | gzip | 2,564.9 | 2.74 | 4.62 | 5.97 | 16.90 | 95,215 |
| 20,000 | 16 | gzip | 2,393.6 | 5.70 | 9.92 | 12.08 | 21.94 | 95,215 |
| 1,500 paced at 500/s | 16 | gzip | 498.6 | 1.05 | 1.61 | 2.15 | 5.72 | 95,215 |

The 100,000-request run took 39.0 seconds. It met a 10 ms p99 target on that workload. The unrestricted 16-client run crossed that target at p99, and both runs had individual requests above 10 ms. The paced run offered 498.5 starts/s, 99.7% of the requested rate.

The response includes `X-Plan-Cache` (`HIT` for the worker cache, `SHARED` for Redis, or `MISS`) and `Server-Timing` for the application duration. Benchmarks above use the time to receive the entire local HTTP body. A single gzip stream supports clients that stop decoding after the first member. The server reuses the cached DEFLATE blocks and uses a stored block for the per-request ID. [DEFLATE format](https://www.rfc-editor.org/rfc/rfc1951.html)

## Cold routing and capacity

After bringing up the optimized stack with an empty cache, Chicago to Milwaukee took **0.85 s with one routing call**. Chicago to Salt Lake City took **3.60 s with three calls**. A repeat of the long route took **2.08 ms with zero calls**. These were individual observations. Do load tests against cached requests, fixtures, or a dedicated routing backend. The public [FOSSGIS service](https://routing.openstreetmap.de/about.html) limits traffic to one request per second and disallows heavy use.

### Scaling the service

- **Warm requests.** Each worker reuses the encoded response from its own cache or shared Redis. Redis keys include the provider, station catalog version and trip parameters. Response IDs remain unique. `SPOTTER_WEB_WORKERS`, `SPOTTER_WEB_THREADS`, and `SPOTTER_REDIS_URL` configure the serving pool. Scope a shared Redis namespace to one deployed application and update the cache key version when the planning contract changes.
- **Cold requests.** Exact-key locks coalesce identical work. Each worker accepts a bounded number of live computations. When that limit is busy, the API returns HTTP 503 with `Retry-After`, so cache hits stay responsive. For volume, configure `SPOTTER_OSRM_URL` to point at a dedicated, colocated routing pool. Size that pool using observed cache-miss rate and routing calls per miss. A product that requires a fast acknowledgement for cold trips can use a pending-job response with its own completion target.
- **One million users.** One plan per user per day is about 12 requests per second on average. One plan per user per minute is about 16,667 requests per second. At the measured 95 KB response size, the latter is about 12.7 Gbit/s of response bodies. Size from peak request rate, route diversity and cache hit rate. Where delivery bandwidth dominates, a versioned geometry response can be cached near end users.
- **Deployment verification.** Load-test the target infrastructure from its intended client regions using paced traffic, realistic trip variety, and deliberate cache misses. Record p95 and p99, throughput, errors, cache hit rate, and egress. Keep a separate fresh-trip completion target.

This local benchmark establishes one serving profile. Million-user capacity requires an actual traffic definition and deployment test.
