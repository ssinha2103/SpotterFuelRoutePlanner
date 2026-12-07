"""Select a bounded, ordered set of priced stops near the baseline route."""

import math
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction

from stations.catalog import catalog_version, stations_in_bounds
from trips.errors import TripError


METER_PER_DEGREE = 111_195.0
CORRIDOR_M = 3 * 1609.344
MAX_STATIONS = 40
CELL_DEGREES = 0.25


@dataclass(frozen=True)
class Candidate:
    station: object
    progress: Decimal
    proximity_m: float

    @property
    def point(self):
        return (self.station.longitude, self.station.latitude)


def longitude_delta(start, end):
    return (end - start + 180) % 360 - 180


def distance_between(left, right):
    longitude = math.radians(longitude_delta(left[0], right[0]))
    latitude = math.radians(right[1] - left[1])
    a = (math.sin(latitude / 2) ** 2
         + math.cos(math.radians(left[1])) * math.cos(math.radians(right[1]))
         * math.sin(longitude / 2) ** 2)
    return 12_742_000 * math.asin(math.sqrt(min(1, a)))


def cell(coord):
    return math.floor(coord / CELL_DEGREES)


def longitude_ranges(west, east):
    if west < -180:
        return ((-180, east), (west + 360, 180))
    if east > 180:
        return ((west, 180), (-180, east - 360))
    return ((west, east),)


def segment_cells(start, finish):
    lat_pad = CORRIDOR_M / METER_PER_DEGREE
    lat_peak = max(abs(start[1]), abs(finish[1])) + lat_pad
    lon_pad = lat_pad / max(0.01, math.cos(math.radians(lat_peak)))
    lon_end = start[0] + longitude_delta(start[0], finish[0])
    south = min(start[1], finish[1]) - lat_pad
    north = max(start[1], finish[1]) + lat_pad
    for west, east in longitude_ranges(min(start[0], lon_end) - lon_pad,
                                      max(start[0], lon_end) + lon_pad):
        for x in range(cell(west), cell(east) + 1):
            for y in range(cell(south), cell(north) + 1):
                yield x, y


def project(point, start, finish):
    x_scale = METER_PER_DEGREE * math.cos(math.radians(point[1]))
    x = longitude_delta(point[0], start[0]) * x_scale
    y = (start[1] - point[1]) * METER_PER_DEGREE
    dx = longitude_delta(start[0], finish[0]) * x_scale
    dy = (finish[1] - start[1]) * METER_PER_DEGREE
    squared = dx * dx + dy * dy
    fraction = max(0.0, min(1.0, -(x * dx + y * dy) / squared)) if squared else 0.0
    return math.hypot(x + fraction * dx, y + fraction * dy), fraction


def select_candidates(route, origin, destination, expected_version):
    shape = route.geometry
    longitudes, latitudes = zip(*shape)
    lat_pad = CORRIDOR_M / METER_PER_DEGREE
    lon_pad = lat_pad / max(0.01, math.cos(math.radians(max(map(abs, latitudes)) + lat_pad)))
    west, east = min(longitudes) - lon_pad, max(longitudes) + lon_pad
    if west < -180 or east > 180 or east - west > 180:
        west, east = -180, 180
    with transaction.atomic():
        if catalog_version() != expected_version:
            raise TripError(503, "STATION_CATALOG_UNAVAILABLE", "The station catalog changed. Retry the trip.")
        pool = stations_in_bounds(west, min(latitudes) - lat_pad, east, max(latitudes) + lat_pad)
        # Exact origin stations must remain available even when the road snap is offset.
        at_origin = stations_in_bounds(*origin, *origin)
    by_id = {station.id: station for station in [*pool, *at_origin]}

    index = defaultdict(list)
    progress = Decimal(0)
    for i, (start, end, distance) in enumerate(zip(shape, shape[1:], route.annotations)):
        for key in segment_cells(start, end):
            index[key].append((i, progress, distance))
        progress += distance

    ranked = []
    origin_matches = []
    for station in by_id.values():
        point = (station.longitude, station.latitude)
        if point == origin:
            origin_matches.append(Candidate(station, Decimal(0), 0))
            continue
        if point == destination:
            continue
        best = None
        for i, start_dist, dist in index[(cell(point[0]), cell(point[1]))]:
            proximity, fraction = project(point, shape[i], shape[i + 1])
            if best is None or proximity < best[0]:
                best = proximity, start_dist + dist * Decimal(str(fraction))
        if best is not None and best[0] <= CORRIDOR_M:
            ranked.append(Candidate(station, best[1], best[0]))
    # Several source IDs can describe the same access point. The cheapest
    # confirmed origin quote dominates the other quotes at that point.
    selected = {}
    if origin_matches:
        best = min(origin_matches, key=lambda c: (c.station.price, c.station.id))
        selected[best.station.id] = best
    if len(ranked) + len(selected) <= MAX_STATIONS:
        selected.update((c.station.id, c) for c in ranked)
    else:
        buckets = defaultdict(list)
        width = max(Decimal(1), progress / 20)
        for item in ranked:
            buckets[min(19, int(item.progress / width))].append(item)
        for group in buckets.values():
            nearest = min(group, key=lambda c: (c.proximity_m, c.station.id))
            cheapest = min(group, key=lambda c: (c.station.price, c.proximity_m, c.station.id))
            selected[nearest.station.id] = nearest
            if len(selected) < MAX_STATIONS:
                selected[cheapest.station.id] = cheapest
        # Origin plus 20 bucket pairs can exceed the cap by one. Keep
        # bucket coverage before filling spare positions by price.
        if len(selected) > MAX_STATIONS:
            removable = set(selected) - {
                min(group, key=lambda c: (c.proximity_m, c.station.id)).station.id
                for group in buckets.values()
            } - {c.station.id for c in origin_matches}
            drop = max(removable, key=lambda k: (selected[k].station.price, k))
            del selected[drop]
        for item in sorted(ranked, key=lambda c: (c.station.price, c.proximity_m, c.station.id)):
            if len(selected) >= MAX_STATIONS:
                break
            selected[item.station.id] = item
    candidates = sorted(selected.values(), key=lambda c: (c.progress, c.point != origin, c.station.id))
    return candidates, len(ranked) + int(bool(origin_matches))
