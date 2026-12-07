"""Orchestrate routing, fuel optimization, and a final road-leg replay."""

import hashlib
import json
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.core.cache import cache

from trips.corridor import distance_between, select_candidates
from trips.errors import TripError
from trips.optimizer import CAPACITY_M, METERS_PER_GALLON, fixed_route, optimize
from trips.routing import RoadRoute, Snap


MILE = Decimal("1609.344")
CENT = Decimal("0.01")


def coordinates(point):
    return {"latitude": point[1], "longitude": point[0]}


def point(location):
    return (location["coordinates"]["longitude"], location["coordinates"]["latitude"])


def round_money(amount):
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def cache_key(prefix, *parts):
    payload = json.dumps(parts, separators=(",", ":"), sort_keys=True)
    return f"spotter:{prefix}:{hashlib.sha256(payload.encode()).hexdigest()}"


def requires_catalog():
    return TripError(503, "STATION_CATALOG_UNAVAILABLE", "Load a priced station catalog before planning a trip with fuel stops.")


def verification_failed():
    return TripError(502, "ROUTE_VERIFICATION_FAILED", "The final road itinerary could not be verified with the available fuel.")


def base_route(router, origin, destination):
    key = cache_key("base", router.name, settings.OSRM_BASE_URL, origin, destination)
    result = cache.get(key)
    if result is None:
        result = router.route((origin, destination), base=True)
        if max(snap.distance for snap in result.waypoints) > 500:
            raise TripError(422, "NO_ROAD_ROUTE", "A supplied location is too far from a drivable road.")
        if not connects_endpoints(result):
            raise TripError(502, "ROUTING_PROVIDER_ERROR", "The route geometry does not match its endpoints.")
        cache.set(key, result)
    return result


def connects_endpoints(route):
    return (distance_between(route.geometry[0], route.waypoints[0].point) <= 5
            and distance_between(route.geometry[-1], route.waypoints[-1].point) <= 5)


def road_graph(route, table, candidates, physical_indices):
    nodes = len(candidates) + 2
    progress = [Decimal(0), *(candidate.progress for candidate in candidates), route.distance]
    graph = [[None] * nodes for _ in range(nodes)]
    enabled = [
        max(table.sources[index].distance, table.destinations[index].distance)
        <= (500 if logical in {0, nodes - 1} else 75)
        and distance_between(table.sources[index].point, table.destinations[index].point) <= 5
        for logical, index in enumerate(physical_indices)
    ]
    if not (enabled[0] and enabled[-1]):
        raise TripError(502, "ROUTING_PROVIDER_ERROR", "The distance matrix could not snap both endpoints.")
    for source in range(nodes - 1):
        if not enabled[source]:
            continue
        for target in range(source + 1, nodes):
            distance = table.distances[physical_indices[source]][physical_indices[target]]
            shared_point = physical_indices[source] == physical_indices[target]
            if shared_point:
                distance = Decimal(0)
            if not enabled[target] or distance is None or distance > CAPACITY_M:
                continue
            if distance == 0 and not shared_point:
                continue
            advance = max(Decimal(0), progress[target] - progress[source])
            if distance <= advance * Decimal("1.03") + 10 * MILE:
                graph[source][target] = distance
    return graph, progress


def unavailable(graph, progress, initial, capped):
    reachable = {0}
    for source, row in enumerate(graph):
        if source not in reachable:
            continue
        remaining = initial * METERS_PER_GALLON if source == 0 else CAPACITY_M
        reachable.update(i for i, distance in enumerate(row)
                         if distance is not None and distance <= remaining)
    return TripError(
        422, "FUEL_PLAN_UNAVAILABLE", "The searched priced stations cannot bridge this route with the available fuel.",
        furthest_route_mile=float(max(progress[i] for i in reachable) / MILE),
        candidate_search_limited=capped,
    )


def distinct_points(points):
    unique = list(dict.fromkeys(points))
    indices = {value: index for index, value in enumerate(unique)}
    return unique, [indices[value] for value in points]


def verify_final(router, solution, graph, prices, initial, points, table, indices):
    physical = []
    physical_to_logical = []
    for index in solution.path:
        value = points[index]
        if not physical or physical[-1] != value:
            physical.append(value)
            physical_to_logical.append(index)
    table_snaps = [table.sources[indices[i]] for i in physical_to_logical]
    try:
        route = router.route(physical, hints=tuple(snap.hint for snap in table_snaps))
    except TripError as exc:
        if exc.code in {"NO_ROAD_ROUTE", "ROUTING_PROVIDER_ERROR"}:
            raise verification_failed() from exc
        raise
    if not connects_endpoints(route):
        raise verification_failed()
    station_points = {points[index] for index in solution.path if prices[index] is not None}
    for index, (snap, expected) in enumerate(zip(route.waypoints, table_snaps, strict=True)):
        limit = 75 if physical[index] in station_points else 500
        if snap.distance > limit or distance_between(snap.point, expected.point) > 5:
            raise verification_failed()

    shape_position = 0
    for waypoint in route.waypoints:
        while shape_position < len(route.geometry) and distance_between(
            route.geometry[shape_position], waypoint.point
        ) > 5:
            shape_position += 1
        if shape_position == len(route.geometry):
            raise verification_failed()

    actual_lengths = []
    snap_by_index = {solution.path[0]: route.waypoints[0]}
    next_physical = 0
    for left, right in zip(solution.path, solution.path[1:]):
        if points[left] == points[right]:
            actual = Decimal(0)
        else:
            actual = route.legs[next_physical]
            next_physical += 1
        expected = graph[left][right]
        if (actual == 0 and expected > 0
                or abs(actual - expected) > max(Decimal(100), expected * Decimal("0.005"))):
            raise verification_failed()
        actual_lengths.append(actual)
        snap_by_index[right] = route.waypoints[next_physical]

    replay = fixed_route(solution.path, actual_lengths, prices, initial)
    if replay is None:
        raise verification_failed()
    return route, replay, snap_by_index


def make_plan(router, origin, destination, initial, starting_price, version):
    start, finish = point(origin), point(destination)
    if start == finish:
        snap = Snap(start, Decimal(0))
        route = RoadRoute((start, finish), Decimal(0), Decimal(0), (), (snap, snap))
        replay = fixed_route((0, 1), [Decimal(0)], [None, None], initial)
        return serialize(router, route, route, replay, [None, None], {0: snap, 1: snap},
                         origin, destination, initial, starting_price, None, "same_location", 0, 0)

    base = base_route(router, start, finish)
    replay = fixed_route((0, 1), list(base.legs), [None, None], initial)
    if replay is not None:
        return serialize(router, base, base, replay, [None, None], dict(enumerate(base.waypoints)),
                         origin, destination, initial, starting_price, None, "direct", 0, 0)

    if version is None:
        raise requires_catalog()
    candidates, corridor_count = select_candidates(base, start, finish, version)
    if not candidates:
        raise TripError(
            422, "FUEL_PLAN_UNAVAILABLE", "No verified priced stations were found along this route.",
            furthest_route_mile=float(initial * 10), candidate_search_limited=False,
        )
    prices = [None, *(candidate.station.price for candidate in candidates), None]
    points = (start, *(candidate.point for candidate in candidates), finish)
    physical, indices = distinct_points(points)
    table = router.table(physical)
    graph, progress = road_graph(base, table, candidates, indices)
    solution = optimize(graph, prices, initial)
    if solution is None:
        raise unavailable(graph, progress, initial, corridor_count > len(candidates))
    route, replay, snaps = verify_final(router, solution, graph, prices, initial, points, table, indices)
    stations = [None, *(candidate.station for candidate in candidates), None]
    return serialize(router, base, route, replay, stations, snaps,
                     origin, destination, initial, starting_price, version, "bounded_corridor",
                     corridor_count, len(candidates))


def map_feature(kind, location, **extra):
    return {
        "type": "Feature", "geometry": {"type": "Point", "coordinates": location},
        "properties": {"kind": kind, **extra},
    }


def serialize(router, base, route, replay, stations, snaps,
              origin, destination, initial, starting_price, version, strategy,
              corridor_count, shortlist_count):
    purchases = replay.purchases
    purchase_indices = {purchase.index for purchase in purchases}
    destination_index = replay.path[-1]

    def waypoint(index):
        value = {"coordinates": coordinates(snaps[index].point)}
        if index == 0:
            return {"kind": "origin", **value}
        if index == destination_index:
            return {"kind": "destination", **value}
        kind = "fuel_stop" if index in purchase_indices else "via"
        return {"kind": kind, "station_id": stations[index].id, **value}

    legs = [{
        "from": waypoint(leg.from_index),
        "to": waypoint(leg.to_index),
        "distance_miles": float(leg.distance_m / MILE),
        "fuel_at_departure_gallons": float(leg.departure_gallons),
        "fuel_at_arrival_gallons": float(leg.arrival_gallons),
    } for leg in replay.legs if strategy != "same_location"]
    features = [
        {"type": "Feature", "geometry": {"type": "LineString", "coordinates": route.geometry},
         "properties": {"kind": "route"}},
        map_feature("origin", snaps[0].point),
        map_feature("destination", snaps[destination_index].point),
    ]
    stops = []
    cash = Decimal(0)
    for number, (purchase, next_purchase) in enumerate(zip(purchases, (*purchases[1:], None)), 1):
        station = stations[purchase.index]
        receipt = round_money(purchase.cost_usd)
        cash += receipt
        following_m = next_purchase.distance_from_start_m if next_purchase else replay.distance_m
        stops.append({
            "number": number, "station_id": station.id, "name": station.name, "address": station.address,
            "city": station.city, "state": station.state,
            "station_coordinates": coordinates((station.longitude, station.latitude)),
            "route_coordinates": coordinates(snaps[purchase.index].point),
            "trip_mile": float(purchase.distance_from_start_m / MILE),
            "miles_to_next_purchase_or_destination": float((following_m - purchase.distance_from_start_m) / MILE),
            "price_per_gallon_usd": format(purchase.price_usd.normalize(), "f"),
            "gallons_purchased": float(purchase.quantity_gallons), "subtotal_usd": str(receipt),
            "arrival_gallons": float(purchase.arrival_gallons), "departure_gallons": float(purchase.departure_gallons),
        })
        features.append(map_feature("fuel_stop", snaps[purchase.index].point,
                                    station_id=station.id, stop_number=number))

    value = None if starting_price is None else round_money(
        cash + min(initial, replay.consumed_gallons) * starting_price
    )
    return {
        "origin": origin,
        "destination": destination,
        "vehicle": {"max_range_miles": 500, "miles_per_gallon": 10, "tank_capacity_gallons": 50,
                    "starting_fuel_gallons": float(initial)},
        "route": {"base_distance_miles": float(base.distance / MILE),
                  "distance_miles": float(replay.distance_m / MILE),
                  "duration_seconds": float(route.duration), "legs": legs},
        "fuel": {"fuel_consumed_gallons": float(replay.consumed_gallons),
                 "fuel_purchased_gallons": float(replay.purchased_gallons),
                 "ending_fuel_gallons": float(replay.ending_gallons), "fuel_purchase_cost_usd": format(cash, ".2f"),
                 "trip_fuel_cost_usd": None if value is None else str(value)},
        "fuel_stops": stops,
        "search": {"strategy": strategy, "corridor_station_count": corridor_count,
                   "shortlisted_station_count": shortlist_count, "shortlist_capped": corridor_count > shortlist_count},
        "data": {"station_catalog_version": version, "station_price_policy": "median_distinct_quotes",
                 "router": router.name},
        "map": {"type": "FeatureCollection", "features": features},
    }
