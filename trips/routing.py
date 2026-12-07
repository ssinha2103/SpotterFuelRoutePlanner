"""OSRM adapter. Coordinates are (longitude, latitude) and distances are meters."""

import json
import math
import socket
from dataclasses import dataclass
from decimal import Decimal
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings
from redis.exceptions import RedisError

from trips.errors import TripError
from trips.plan_cache import shared_cache


Point = tuple[float, float]
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_rate_lock = Lock()
_last_start = float("-inf")


@dataclass(frozen=True)
class Snap:
    point: Point
    distance: Decimal
    hint: str = ""


@dataclass(frozen=True)
class RoadRoute:
    geometry: tuple[Point, ...]
    distance: Decimal
    duration: Decimal
    legs: tuple[Decimal, ...]
    waypoints: tuple[Snap, ...]
    annotations: tuple[Decimal, ...] = ()


@dataclass(frozen=True)
class RoadTable:
    distances: tuple[tuple[Decimal | None, ...], ...]
    sources: tuple[Snap, ...]
    destinations: tuple[Snap, ...]


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ValueError("Invalid number")
    result = Decimal(value)
    if not result.is_finite() or result < 0:
        raise ValueError("Invalid measurement")
    return result


def point(value):
    longitude, latitude = value
    if any(isinstance(v, bool) or not isinstance(v, (int, Decimal)) for v in value):
        raise ValueError("Invalid coordinate")
    longitude, latitude = float(longitude), float(latitude)
    if not (-180 <= longitude <= 180 and -90 <= latitude <= 90):
        raise ValueError("Invalid coordinate")
    return (longitude, latitude)


def parse_snap(row):
    if not isinstance(row, dict):
        raise ValueError("Invalid snapped waypoint")
    hint = row.get("hint", "")
    if not isinstance(hint, str):
        raise ValueError("Invalid snap hint")
    return Snap(point(row["location"]), number(row["distance"]), hint)


def agrees(left, right, *, minimum=Decimal("2")):
    return abs(left - right) <= max(minimum, right * Decimal("0.0001"))


def routing_timeout():
    return TripError(504, "ROUTING_TIMEOUT", "The routing request timed out.")


def reserve_routing_slot(base_url, deadline):
    """Space routing calls across all workers that share one Redis service."""
    global _last_start
    host = urlsplit(base_url).hostname
    interval = getattr(settings, "OSRM_MIN_INTERVAL_MS", 1000)
    if host == "routing.openstreetmap.de":
        interval = max(1000, interval)
    if not interval:
        return

    client = shared_cache()
    if client is None:
        with _rate_lock:
            delay = max(0.0, interval / 1000 - (monotonic() - _last_start))
            if delay >= deadline - monotonic():
                raise routing_timeout()
            if delay:
                sleep(delay)
            _last_start = monotonic()
        return

    key = f"spotter:router:admission:{host}"
    try:
        while monotonic() < deadline:
            if client.set(key, "1", nx=True, px=interval):
                return
            delay = max(0.02, client.pttl(key) / 1000)
            if delay >= deadline - monotonic():
                break
            sleep(delay)
    except RedisError as exc:
        raise TripError(
            503, "ROUTING_UNAVAILABLE", "The shared routing limit is temporarily unavailable.",
            retry_after="2",
        ) from exc
    raise routing_timeout()


class OsrmRouter:
    name = "osrm-car"

    def __init__(self, base_url, user_agent):
        self.base_url = base_url
        self.user_agent = user_agent
        self.calls = 0
        self.deadline = monotonic() + 15
        self.opener = build_opener(NoRedirects)

    def _call(self, service, points, params, *, seconds):
        if self.calls >= 3:
            raise TripError(502, "ROUTING_PROVIDER_ERROR", "The routing call budget was exhausted.")
        coordinates = ";".join(f"{lon:.7f},{lat:.7f}" for lon, lat in points)
        url = f"{self.base_url}/{service}/v1/driving/{coordinates}?{urlencode(params)}"
        request = Request(url, headers={"User-Agent": self.user_agent, "Accept": "application/json"})
        reserve_routing_slot(self.base_url, self.deadline)
        timeout = min(seconds, self.deadline - monotonic())
        if timeout <= 0:
            raise routing_timeout()
        self.calls += 1
        try:
            with self.opener.open(request, timeout=timeout) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            if exc.code == 429 or exc.code >= 500:
                retry_after = exc.headers.get("Retry-After")
                raise TripError(
                    503, "ROUTING_UNAVAILABLE", "The road routing service is temporarily unavailable.",
                    **({"retry_after": retry_after} if retry_after else {}),
                ) from exc
            if exc.code == 400:
                body = exc.read(MAX_RESPONSE_BYTES + 1)
            else:
                raise TripError(502, "ROUTING_PROVIDER_ERROR", "The routing service rejected the request.") from exc
        except (TimeoutError, socket.timeout) as exc:
            raise TripError(504, "ROUTING_TIMEOUT", "The routing request timed out.") from exc
        except URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise TripError(504, "ROUTING_TIMEOUT", "The routing request timed out.") from exc
            raise TripError(503, "ROUTING_UNAVAILABLE", "Could not connect to the road routing service.") from exc
        except OSError as exc:
            raise TripError(503, "ROUTING_UNAVAILABLE", "The routing connection was interrupted.") from exc
        if monotonic() > self.deadline:
            raise TripError(504, "ROUTING_TIMEOUT", "The routing request timed out.")
        try:
            if len(body) > MAX_RESPONSE_BYTES:
                raise ValueError("Response too large")
            data = json.loads(body, parse_float=Decimal)
            code = data["code"]
            if not isinstance(code, str):
                raise ValueError("Invalid router response code")
        except (ValueError, KeyError, TypeError) as exc:
            raise TripError(502, "ROUTING_PROVIDER_ERROR", "The router returned malformed data.") from exc
        if code != "Ok":
            if code in {"NoRoute", "NoSegment"} and service == "route":
                raise TripError(422, "NO_ROAD_ROUTE", "The router could not connect the supplied locations.")
            raise TripError(502, "ROUTING_PROVIDER_ERROR", "The router did not return the requested road data.")
        return data

    def route(self, points, *, base=False, hints=()):
        params = {"geometries": "geojson", "overview": "full", "steps": "false",
                  "continue_straight": "false", "generate_hints": "true"}
        if base:
            params["annotations"] = "distance"
        if hints and all(hints):
            params["hints"] = ";".join(hints)
        data = self._call("route", points, params, seconds=4)
        try:
            result = data["routes"][0]
            if result["geometry"]["type"] != "LineString":
                raise ValueError("Expected a LineString")
            geometry = tuple(point(value) for value in result["geometry"]["coordinates"])
            distance = number(result["distance"])
            duration = number(result["duration"])
            legs = tuple(number(leg["distance"]) for leg in result["legs"])
            snaps = tuple(parse_snap(row) for row in data["waypoints"])
            annotations = (
                tuple(number(v) for leg in result["legs"] for v in leg["annotation"]["distance"])
                if base else ()
            )
            if len(geometry) < 2 or len(snaps) != len(points) or len(legs) != len(points) - 1:
                raise ValueError("Inconsistent waypoints")
            if not agrees(distance, sum(legs)):
                raise ValueError("Inconsistent total distance")
            if base and (
                len(annotations) != len(geometry) - 1 or not agrees(distance, sum(annotations))
            ):
                raise ValueError("Inconsistent distance annotations")
        except (IndexError, KeyError, TypeError, ValueError) as exc:
            raise TripError(502, "ROUTING_PROVIDER_ERROR", "The router returned an inconsistent itinerary.") from exc
        return RoadRoute(geometry, distance, duration, legs, snaps, annotations)

    def table(self, points):
        data = self._call("table", points, {"annotations": "distance", "generate_hints": "true"}, seconds=7)
        try:
            distances = tuple(
                tuple(number(value) if value is not None else None for value in row)
                for row in data["distances"]
            )
            sources = tuple(parse_snap(row) for row in data["sources"])
            destinations = tuple(parse_snap(row) for row in data["destinations"])
            size = len(points)
            if not (len(distances) == len(sources) == len(destinations) == size):
                raise ValueError("Wrong table size")
            if any(len(row) != size for row in distances):
                raise ValueError("Wrong table row size")
        except (KeyError, TypeError, ValueError) as exc:
            raise TripError(502, "ROUTING_PROVIDER_ERROR", "The router returned an invalid distance table.") from exc
        return RoadTable(distances, sources, destinations)
