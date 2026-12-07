#!/usr/bin/env python3
"""Measure a warmed trip plan using one HTTP connection per concurrent client."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import gzip
import http.client
import json
import math
import threading
from time import perf_counter, sleep
from urllib.parse import urlsplit


@dataclass
class Sample:
    elapsed_ms: float
    started_at: float
    status: int | None = None
    encoding: str | None = None
    download_bytes: int = 0
    reused_socket: bool = False
    error: str | None = None
    body: bytes = b""


class Pacer:
    def __init__(self, rate):
        self.interval = 1 / rate
        self.lock = threading.Lock()
        self.next_start = 0.0

    def wait(self):
        with self.lock:
            now = perf_counter()
            scheduled = max(now, self.next_start)
            if scheduled > now:
                sleep(scheduled - now)
            wakeup = perf_counter()
            # Absorb minor scheduler jitter. A larger slip starts a fresh interval.
            if wakeup - scheduled >= self.interval / 4:
                scheduled = wakeup
            self.next_start = scheduled + self.interval


def positive_integer(value):
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--origin", default="Chicago, IL")
    parser.add_argument("--destination", default="Salt Lake City, UT")
    parser.add_argument("--requests", type=positive_integer, default=200)
    parser.add_argument("--concurrency", type=positive_integer, default=8)
    parser.add_argument("--rate", type=float, help="target aggregate request starts per second")
    parser.add_argument("--timeout", type=float, default=20, help="socket timeout in seconds")
    parser.add_argument("--encoding", choices=("gzip", "identity"), default="gzip")
    parser.add_argument("--compare-identity", action="store_true", help="run gzip followed by identity")
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be finite and positive")
    if args.concurrency > args.requests:
        parser.error("--concurrency cannot exceed --requests")
    if args.rate is not None and (not math.isfinite(args.rate) or args.rate <= 0):
        parser.error("--rate must be finite and positive")
    url = urlsplit(args.base_url)
    try:
        url.port
    except ValueError as error:
        parser.error(str(error))
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.path not in ("", "/") or url.query or url.fragment):
        parser.error("--base-url must be an HTTP(S) origin without a path, query, or credentials")
    return args, url


def connection_for(url, timeout):
    connection = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    return connection(url.hostname, url.port, timeout=timeout)


def request(connection, payload, encoding, *, reused=False, capture=False):
    started = perf_counter()
    try:
        connection.request("POST", "/api/v1/trip-plans", body=payload, headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": encoding,
        })
        response = connection.getresponse()
        body = response.read()
        elapsed_ms = (perf_counter() - started) * 1000
        return Sample(
            elapsed_ms=elapsed_ms,
            started_at=started,
            status=response.status,
            encoding=response.getheader("Content-Encoding", "identity").strip().lower(),
            download_bytes=len(body),
            reused_socket=reused,
            body=body if capture or response.status != 200 else b"",
        )
    except (OSError, http.client.HTTPException) as error:
        connection.close()
        return Sample((perf_counter() - started) * 1000, started, error=type(error).__name__)


def routing_calls(sample):
    if sample.status != 200:
        raise ValueError(f"unexpected response {sample.status or sample.error}: {response_preview(sample)}")
    try:
        body = gzip.decompress(sample.body) if sample.encoding == "gzip" else sample.body
        value = json.loads(body)["search"]["routing_calls"]
    except (EOFError, KeyError, OSError, TypeError, ValueError) as error:
        raise ValueError("response lacks a usable search.routing_calls value") from error
    if type(value) is not int or value < 0:
        raise ValueError("response lacks a valid routing call count")
    return value


def response_preview(sample):
    body = sample.body
    if sample.encoding == "gzip":
        try:
            body = gzip.decompress(body)
        except (EOFError, OSError):
            pass
    return body[:180].decode("utf-8", errors="replace")


def prewarm(args, url, payload, encoding):
    connection = connection_for(url, args.timeout)
    try:
        first = request(connection, payload, encoding, capture=True)
        first_calls = routing_calls(first)
        second = request(connection, payload, encoding, capture=True)
        second_calls = routing_calls(second)
        if second_calls != 0:
            raise ValueError("the second preflight request was not cached")
    except ValueError as error:
        raise ValueError(f"Preflight failed ({encoding}): {error}") from error
    finally:
        connection.close()
    print(f"Preflight routing calls: {first_calls}, {second_calls} (excluded from timing)")


def percentile(sorted_values, fraction):
    return sorted_values[math.ceil(len(sorted_values) * fraction) - 1]


def report_pace(target, samples):
    if len(samples) < 2:
        print(f"Paced offered load: target {target:g} req/s, at least two starts needed to measure")
        return
    first = min(sample.started_at for sample in samples)
    last = max(sample.started_at for sample in samples)
    observed = (len(samples) - 1) / (last - first)
    share = observed / target
    attainment = "within 5% of target" if .95 <= share <= 1.05 else "outside 5% of target"
    print(f"Paced offered load: target {target:g} req/s, observed {observed:,.1f} starts/s "
          f"({share:.1%} of target, {attainment})")


def measure(args, url, payload, encoding):
    print(f"\nRequested encoding: {encoding}")
    prewarm(args, url, payload, encoding)
    starts = []
    ready = threading.Barrier(args.concurrency + 1, action=lambda: starts.append(perf_counter()))
    pacer = Pacer(args.rate) if args.rate is not None else None

    def client(count):
        connection = connection_for(url, args.timeout)
        samples = []
        previous_socket = None
        try:
            try:
                connection.connect()
            except OSError:
                connection.close()
            ready.wait()
            for index in range(count):
                if pacer:
                    pacer.wait()
                sample = request(
                    connection, payload, encoding, reused=previous_socket is not None and connection.sock is previous_socket,
                    capture=(index == 0),
                )
                samples.append(sample)
                previous_socket = connection.sock
            return samples, perf_counter()
        finally:
            connection.close()

    base, extra = divmod(args.requests, args.concurrency)
    with ThreadPoolExecutor(max_workers=args.concurrency) as executor:
        futures = [executor.submit(client, base + (index < extra)) for index in range(args.concurrency)]
        ready.wait()
        results = [future.result() for future in futures]
    wall_seconds = max(finished for _, finished in results) - starts[0]
    samples = [sample for client_samples, _ in results for sample in client_samples]
    successes = [sample for sample in samples if sample.status == 200]
    statuses = Counter(sample.status for sample in samples if sample.status is not None)
    errors = Counter(sample.error for sample in samples if sample.error is not None)
    if pacer:
        report_pace(args.rate, samples)
    print(f"HTTP status: {dict(sorted(statuses.items()))}; transport errors: {dict(sorted(errors.items()))}")
    print(f"HTTP 200 throughput: {len(successes) / wall_seconds:,.1f} req/s over {wall_seconds:.3f} s")
    print(f"Socket reuse: {sum(sample.reused_socket for sample in samples)}/{args.requests - args.concurrency} eligible requests")
    if successes:
        times = sorted(sample.elapsed_ms for sample in successes)
        print("HTTP 200 latency (ms, nearest rank): "
              f"p50 {percentile(times, .5):.2f}, p95 {percentile(times, .95):.2f}, "
              f"p99 {percentile(times, .99):.2f}, max {times[-1]:.2f}")
        encodings = Counter(sample.encoding for sample in successes)
        print(f"Response encodings: {dict(sorted(encodings.items()))}; "
              f"mean encoded body: {sum(sample.download_bytes for sample in successes) / len(successes):,.1f} bytes")
    rejected = next((sample for sample in samples if sample.status not in (None, 200)), None)
    if rejected:
        print(f"First non-200 body: {response_preview(rejected)}")
    sampled_calls = Counter()
    for client_samples, _ in results:
        if client_samples[0].status == 200:
            sampled_calls[routing_calls(client_samples[0])] += 1
    print(f"Routing calls in each client's first timed 200, sampled once: {dict(sorted(sampled_calls.items()))}")
    return len(successes) == len(samples) and not any(calls != 0 for calls in sampled_calls)


def main():
    args, url = arguments()
    payload = json.dumps({"origin": args.origin, "destination": args.destination}).encode()
    print(f"Target: {args.base_url}; requests per run: {args.requests}; clients: {args.concurrency}")
    print(f"Trip: {args.origin} → {args.destination}")
    encodings = ("gzip", "identity") if args.compare_identity else (args.encoding,)
    try:
        outcomes = [measure(args, url, payload, encoding) for encoding in encodings]
    except ValueError as error:
        print(error)
        return 1
    return 0 if all(outcomes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
