import json
import logging
import math
import re
from decimal import Decimal
from time import perf_counter
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import DatabaseError
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from stations.catalog import catalog_version
from trips.errors import TripError
from trips.fixtures import FixtureRouter
from trips.plan_cache import cold_slot, encode_plan, plan_lock, plan_response, read_plan, save_plan
from trips.places import LocationError, resolve_location
from trips.planner import cache_key, make_plan, point
from trips.routing import OsrmRouter


LOG = logging.getLogger("trips.api")
REQUIRED_FIELDS = {"origin", "destination"}
REQUEST_FIELDS = REQUIRED_FIELDS | {"starting_fuel_gallons", "starting_fuel_price_per_gallon_usd"}
PRICE_PATTERN = re.compile(r"(?:0|[1-9][0-9]{0,2})(?:\.[0-9]{1,9})?")
REASON = {
    400: "Invalid request",
    422: "Trip cannot be planned",
    502: "Road verification failed",
    503: "Service temporarily unavailable",
    504: "Routing timed out",
}


def invalid(detail, *, field=None):
    return TripError(400, "INVALID_REQUEST", detail, **({"field": field} if field else {}))


def valid_number(value, lower, upper):
    return type(value) in {int, float} and lower <= value <= upper and math.isfinite(value)


def validate_location(value, field):
    if isinstance(value, str):
        if not value.strip() or len(value) > 128:
            raise invalid("Provide a U.S. city name with up to 128 characters.", field=field)
    elif not (isinstance(value, dict) and value.keys() == {"latitude", "longitude"}
              and valid_number(value["latitude"], -90, 90)
              and valid_number(value["longitude"], -180, 180)):
        raise invalid("Use a U.S. city such as Chicago, IL, or latitude and longitude.", field=field)
    try:
        return resolve_location(value)
    except LocationError as exc:
        details = {"field": field}
        if exc.alternatives:
            details["alternatives"] = exc.alternatives
        status = 400 if exc.code == "INVALID_REQUEST" else 422
        raise TripError(status, exc.code, exc.detail, **details) from exc


def parse(request):
    if request.content_type != "application/json":
        raise invalid("Send the request as application/json.")
    try:
        body = request.body
        if len(body) > 16384:
            raise ValueError("Payload too large")
        raw = json.loads(body)
    except (ValueError, RequestDataTooBig) as exc:
        raise invalid("Send a valid JSON object of at most 16 KB.") from exc
    if not isinstance(raw, dict) or not REQUIRED_FIELDS <= raw.keys() <= REQUEST_FIELDS:
        raise invalid("Provide origin and destination. Optional fields are starting fuel and its price.")
    fuel = raw.get("starting_fuel_gallons", 50)
    if not valid_number(fuel, 0, 50):
        raise invalid("Starting fuel must be a number between 0 and 50 gallons.", field="starting_fuel_gallons")
    price = raw.get("starting_fuel_price_per_gallon_usd")
    if "starting_fuel_price_per_gallon_usd" in raw and (
        not isinstance(price, str) or not PRICE_PATTERN.fullmatch(price)
    ):
        raise invalid("Supply the starting price as a nonnegative USD decimal string.",
                      field="starting_fuel_price_per_gallon_usd")
    initial = Decimal(str(fuel))
    starting_price = Decimal(price) if price is not None else None
    return validate_location(raw["origin"], "origin"), validate_location(raw["destination"], "destination"), initial, starting_price


def problem(error, request_id):
    fields = dict(error.extra)
    retry_after = fields.pop("retry_after", None)
    response = JsonResponse({
        "type": f"/problems/{error.code.lower().replace('_', '-')}",
        "title": REASON[error.status],
        "status": error.status,
        "code": error.code,
        "detail": error.detail,
        "request_id": request_id,
        **fields,
    }, status=error.status, content_type="application/problem+json")
    if retry_after:
        response["Retry-After"] = retry_after
    return response


@require_GET
def index(request):
    return render(request, "trips/index.html", {
        "route_mode": settings.SPOTTER_MODE,
        "demo_origin": "Chicago, IL",
        "demo_destination": "Salt Lake City, UT",
    })


@require_GET
def health(request):
    try:
        ready = catalog_version() is not None
    except DatabaseError:
        ready = False
    if not ready:
        return problem(TripError(503, "STATION_CATALOG_UNAVAILABLE", "The local station catalog is not ready."),
                       uuid4().hex)
    return JsonResponse({"status": "ready"})


@csrf_exempt
@require_POST
def trip_plans(request):
    # The calculator accepts JSON only, has no authentication state, and
    # needs to accept plain API clients such as Postman.
    request_id = uuid4().hex
    started = perf_counter()
    router = None
    cache_state = "MISS"
    status = 500
    try:
        origin, destination, initial, starting_price = parse(request)
        version = catalog_version()
        key = cache_key("wire-v1", settings.SPOTTER_MODE, settings.OSRM_BASE_URL, version,
                        origin, destination, str(initial), str(starting_price))
        body, cache_state = read_plan(key)
        if body is None:
            with cold_slot(), plan_lock(key):
                body, cache_state = read_plan(key)
                if body is None:
                    if settings.SPOTTER_MODE == "fixture":
                        router = FixtureRouter(point(origin), point(destination))
                    else:
                        router = OsrmRouter(settings.OSRM_BASE_URL, settings.OSRM_USER_AGENT)
                    result = make_plan(router, origin, destination, initial, starting_price, version)
                    body = encode_plan(result)
                    save_plan(key, body)
                    if router.calls:
                        body = encode_plan(result, calls=router.calls)
        status = 200
        return plan_response(body, request_id, request.headers.get("Accept-Encoding", ""), cache_state,
                             (perf_counter() - started) * 1000)
    except TripError as exc:
        status = exc.status
        return problem(exc, request_id)
    except DatabaseError:
        status = 503
        LOG.exception("Station catalog read failed request_id=%s", request_id)
        return problem(TripError(503, "STATION_CATALOG_UNAVAILABLE", "The local station catalog is not ready."),
                       request_id)
    finally:
        if cache_state != "HIT" or status != 200 or request_id.endswith("00"):
            LOG.info("trip_plan request_id=%s status=%d elapsed_ms=%.1f routing_calls=%d cache=%s",
                     request_id, status, (perf_counter() - started) * 1000, router.calls if router else 0, cache_state)
