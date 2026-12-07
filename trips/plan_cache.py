"""Share completed trip responses without encoding the route on every hit."""

import gzip
import json
import logging
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from threading import BoundedSemaphore, Lock
from zlib import crc32

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from trips.errors import TripError


LOG = logging.getLogger(__name__)
PLAN_TTL = 600
LOCAL_TTL = 60
LOCAL_PLAN_BYTES = 1024 * 1024
_locks_guard = Lock()
_locks = {}
_cold_slots = BoundedSemaphore(2)


@lru_cache(maxsize=4)
def redis_connection(url):
    return Redis.from_url(
        url,
        socket_connect_timeout=0.25,
        socket_timeout=0.5,
        retry=Retry(NoBackoff(), 0),
        health_check_interval=30,
    )


def shared_cache():
    url = getattr(settings, "SPOTTER_REDIS_URL", "")
    return redis_connection(url) if url else None


@dataclass(frozen=True, slots=True)
class PlanBody:
    tail: bytes
    gzip_tail: bytes


def encode_plan(result, calls=0):
    payload = {**result, "search": {**result["search"], "routing_calls": calls}}
    tail = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("ascii")[1:]
    return PlanBody(tail, gzip.compress(tail, compresslevel=4, mtime=0))


def read_plan(key):
    result = cache.get(key)
    if result is not None:
        return result, "HIT"
    client = shared_cache()
    if client is not None:
        try:
            with client.pipeline(transaction=True) as pipeline:
                compressed, expires_ms = pipeline.get(key).pttl(key).execute()
            if compressed is not None and expires_ms > 0:
                result = PlanBody(gzip.decompress(compressed), compressed)
                if len(result.tail) <= LOCAL_PLAN_BYTES:
                    cache.set(key, result, timeout=min(LOCAL_TTL, expires_ms / 1000))
                return result, "SHARED"
        except (RedisError, OSError, EOFError):
            LOG.warning("Could not read shared trip cache", exc_info=True)
    return None, "MISS"


def save_plan(key, body):
    client = shared_cache()
    if len(body.tail) <= LOCAL_PLAN_BYTES:
        cache.set(key, body, timeout=LOCAL_TTL if client is not None else PLAN_TTL)
    if client is not None:
        try:
            client.set(key, body.gzip_tail, ex=PLAN_TTL)
        except RedisError:
            LOG.warning("Could not write shared trip cache", exc_info=True)


def can_plan_later():
    return TripError(503, "ROUTING_UNAVAILABLE", "Route planning is busy. Please retry shortly.", retry_after="2")


@contextmanager
def cold_slot() -> Iterator[None]:
    # L1/L2 hits bypass this. Bound the number of live misses waiting in
    # each process so a slow provider cannot consume every worker thread.
    if settings.SPOTTER_MODE != "live":
        yield
        return
    if not _cold_slots.acquire(blocking=False):
        raise can_plan_later()
    try:
        yield
    finally:
        _cold_slots.release()


@contextmanager
def plan_lock(key) -> Iterator[None]:
    """Only requests for the same plan wait behind its cache miss."""
    with _locks_guard:
        entry = _locks.setdefault(key, [Lock(), 0])
        entry[1] += 1
    lock = entry[0]
    acquired = False
    distributed = None
    try:
        acquired = lock.acquire(timeout=16)
        if not acquired:
            raise can_plan_later()
        client = shared_cache()
        if client is not None:
            distributed = client.lock(f"{key}:compute", timeout=22, blocking_timeout=16, sleep=0.05)
            try:
                locked = distributed.acquire()
            except RedisError as exc:
                raise can_plan_later() from exc
            if not locked:
                raise can_plan_later()
        try:
            yield
        finally:
            if distributed is not None:
                try:
                    distributed.release()
                except RedisError:
                    LOG.warning("Could not release shared trip lock", exc_info=True)
    finally:
        if acquired:
            lock.release()
        with _locks_guard:
            entry[1] -= 1
            if entry[1] == 0:
                del _locks[key]


def accepts_gzip(value):
    weights = {}
    for entry in value.lower().split(","):
        coding, _, options = entry.strip().partition(";")
        weight = 1.0
        for option in options.split(";"):
            name, _, amount = option.strip().partition("=")
            if name.strip() == "q":
                try:
                    weight = float(amount)
                except ValueError:
                    weight = 0.0
        weights[coding.strip()] = weight
    return 0 < weights.get("gzip", weights.get("*", 0)) <= 1


def gzip_with_prefix(prefix, body):
    # gzip.compress produces a fixed ten-byte header and eight-byte trailer.
    # Prepend a non-final stored DEFLATE block at a byte boundary. Reuse the
    # encoded plan blocks and update the trailer to cover the entire message.
    size = len(prefix)
    stored_block = b"\x00" + struct.pack("<HH", size, size ^ 0xffff) + prefix
    trailer = struct.pack("<II", crc32(body.tail, crc32(prefix)), (size + len(body.tail)) & 0xffffffff)
    encoded = memoryview(body.gzip_tail)
    return b"".join((encoded[:10], stored_block, encoded[10:-8], trailer))


def plan_response(body, request_id, encoding, cache_state, elapsed_ms):
    prefix = b'{"request_id":"' + request_id.encode("ascii") + b'",'
    compressed = (
        len(body.gzip_tail) + 32 < len(body.tail)
        and accepts_gzip(encoding)
    )
    if compressed:
        content = gzip_with_prefix(prefix, body)
    else:
        content = prefix + body.tail
    response = HttpResponse(content, content_type="application/json")
    if compressed:
        response["Content-Encoding"] = "gzip"
    response["Content-Length"] = str(len(content))
    response["Vary"] = "Accept-Encoding"
    response["Cache-Control"] = "no-store"
    response["X-Plan-Cache"] = cache_state
    response["Server-Timing"] = f"plan;dur={elapsed_ms:.2f}"
    return response
