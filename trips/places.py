import gzip
import heapq
import json
import math
import re
import unicodedata
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import chain
from pathlib import Path
from typing import NotRequired, TypedDict

GEOGRAPHY_DIR = Path(__file__).resolve().parents[1] / "data" / "geography"
MAX_PLACE_QUERY_LENGTH = 128
MAX_PLACE_SUGGESTIONS = 8
PRECOMPUTED_PREFIX_LENGTH = 3
PLACE_SUFFIX = re.compile(
    r"\s+(?:city and borough|urban county|metropolitan government(?: \(balance\))?|"
    r"consolidated government(?: \(balance\))?|city-county(?: \(balance\))?|"
    r"municipality|town|city(?: \(balance\))?|village|borough|CDP)$",
    re.IGNORECASE,
)
CONSOLIDATED_PLACE_NAMES = {
    ("GA", "Athens-Clarke County unified government (balance)"): "Athens",
    ("GA", "Augusta-Richmond County consolidated government (balance)"): "Augusta",
    ("HI", "Urban Honolulu CDP"): "Honolulu",
    ("KY", "Louisville/Jefferson County metro government (balance)"): "Louisville",
    ("TN", "Nashville-Davidson metropolitan government (balance)"): "Nashville",
}
PLACE_ALIASES = {
    "nyc": ("new york", "NY"),
    "new york city": ("new york", "NY"),
    "washington dc": ("washington", "DC"),
    "dc": ("washington", "DC"),
    "sf": ("san francisco", "CA"),
    "san fran": ("san francisco", "CA"),
    "la": ("los angeles", "CA"),
    "philly": ("philadelphia", "PA"),
    "saint louis": ("st louis", "MO"),
    "saint paul": ("st paul", "MN"),
    "ft worth": ("fort worth", "TX"),
}


class Coordinates(TypedDict):
    latitude: float
    longitude: float


class ResolvedLocation(TypedDict):
    label: str
    method: str
    coordinates: Coordinates


class PlaceSuggestion(ResolvedLocation):
    requires_coordinates: NotRequired[bool]


@dataclass(frozen=True, slots=True)
class CensusPlace:
    state: str
    name: str
    latitude: float
    longitude: float
    population: int = field(compare=False)

    def resolved(self) -> ResolvedLocation:
        return {
            "label": f"{self.name}, {self.state}",
            "method": "census_place",
            "coordinates": {"latitude": self.latitude, "longitude": self.longitude},
        }


@dataclass(frozen=True, slots=True)
class Geography:
    states: dict[str, str]
    places: dict[str, tuple[CensusPlace, ...]]
    sorted_names: tuple[str, ...]
    short_prefixes: dict[tuple[str | None, str], tuple[CensusPlace, ...]]


class LocationError(ValueError):
    def __init__(
        self, code: str, detail: str, alternatives: list[ResolvedLocation] | None = None
    ):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.alternatives = alternatives if alternatives is not None else []


def _normalize(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    text = "".join(
        " " if ch in "-/‐‑–—" else ch
        for ch in normalized
        if ch.isalnum() or ch.isspace() or ch in "-/‐‑–—"
    )
    return " ".join(text.split())


def _place_names(state: str, display_name: str) -> tuple[str, str]:
    stripped = PLACE_SUFFIX.sub("", display_name)
    return CONSOLIDATED_PLACE_NAMES.get((state, display_name), stripped), stripped


def _ranking(place: CensusPlace):
    return -place.population, place.name, place.state, place.latitude, place.longitude


def _top_places(candidates, limit=MAX_PLACE_SUGGESTIONS):
    return heapq.nsmallest(limit, set(candidates), key=_ranking)


def _short_prefix_index(places):
    # Short aliases are the widest searches. Keep only their best results in each scope.
    candidates = defaultdict(list)
    for alias, matches in places.items():
        for size in range(1, min(len(alias), PRECOMPUTED_PREFIX_LENGTH) + 1):
            prefix = alias[:size]
            candidates[None, prefix].extend(matches)
            for place in matches:
                candidates[place.state, prefix].append(place)
    return {key: tuple(_top_places(matches)) for key, matches in candidates.items()}


@lru_cache(maxsize=1)
def _geography() -> Geography:
    with gzip.open(GEOGRAPHY_DIR / "places.json.gz", "rt", encoding="utf-8") as file:
        states, places = json.load(file)
    with gzip.open(GEOGRAPHY_DIR / "place-population.json.gz", "rt", encoding="utf-8") as file:
        populations = {tuple(row[:4]): row[4] for row in json.load(file)}
    by_name = defaultdict(set)
    for state, display_name, latitude, longitude in places:
        label, name = _place_names(state, display_name)
        population = populations.get((state, display_name, latitude, longitude), 0)
        place = CensusPlace(state, label, latitude, longitude, population)
        for alias in {_normalize(label), _normalize(name), _normalize(display_name)}:
            by_name[alias].add(place)
    states_by_name = {_normalize(name): code for code, name in states.items()}
    states_by_name.update({code.casefold(): code for code in states})
    states_by_name.update({"washington dc": "DC", "washington d c": "DC", "d c": "DC"})
    for alias, (city, state) in PLACE_ALIASES.items():
        by_name[alias].update(place for place in by_name[city] if place.state == state)
    exact = {name: tuple(matches) for name, matches in by_name.items()}
    return Geography(states_by_name, exact, tuple(sorted(exact)), _short_prefix_index(exact))


def _search_parts(query: str, index: Geography):
    city, separator, region = query.partition(",")
    name = _normalize(city)
    if separator:
        state_prefix = _normalize(region)
        if not state_prefix:
            return name, None
        if state_prefix in index.states:
            return name, {index.states[state_prefix]}
        return name, {code for alias, code in index.states.items() if alias.startswith(state_prefix)}
    if name not in index.places:
        words = name.split()
        for size in range(min(4, len(words) - 1), 0, -1):
            state = index.states.get(" ".join(words[-size:]))
            if state:
                return " ".join(words[:-size]), {state}
    return name, None


def _prefix_matches(name, states, index: Geography):
    if len(name) <= PRECOMPUTED_PREFIX_LENGTH:
        scopes = (None,) if states is None else states
        return chain.from_iterable(index.short_prefixes.get((state, name), ()) for state in scopes)
    start = bisect_left(index.sorted_names, name)
    end = bisect_left(index.sorted_names, f"{name}\U0010ffff", lo=start)
    return (
        place for alias in index.sorted_names[start:end] for place in index.places[alias]
        if states is None or place.state in states
    )


def suggest_places(query: str, limit: int = MAX_PLACE_SUGGESTIONS) -> list[PlaceSuggestion]:
    """Find ranked Census places by city prefix and an optional state qualifier."""
    limit = min(MAX_PLACE_SUGGESTIONS, limit)
    if limit <= 0 or not isinstance(query, str) or not query.strip() or len(query) > MAX_PLACE_QUERY_LENGTH:
        return []
    index = _geography()
    name, states = _search_parts(query, index)
    if not name or (states is not None and not states):
        return []
    exact = {place for place in index.places.get(name, ()) if states is None or place.state in states}
    matches = _top_places(exact, limit)
    if len(matches) < limit:
        matches.extend(_top_places(
            (place for place in _prefix_matches(name, states, index) if place not in exact),
            limit - len(matches),
        ))
    suggestions = []
    for place in matches:
        result: PlaceSuggestion = {**place.resolved()}
        exact_label = index.places[_normalize(place.name)]
        if sum(candidate.state == place.state for candidate in exact_label) > 1:
            result["requires_coordinates"] = True
        suggestions.append(result)
    return suggestions


@lru_cache(maxsize=1)
def _bounds():
    with gzip.open(GEOGRAPHY_DIR / "states.json.gz", "rt", encoding="utf-8") as file:
        return json.load(file)


def preload_geography():
    """Load the immutable place index and boundaries before workers fork."""
    _geography()
    _bounds()


def _contained(x: float, y: float, rings) -> bool:
    inside = False
    for west, south, east, north, ring in rings:
        if not west <= x <= east or not south <= y <= north:
            continue
        previous_x, previous_y = ring[-1]
        for point_x, point_y in ring:
            cross = (x - point_x) * (previous_y - point_y) - (y - point_y) * (previous_x - point_x)
            if (
                abs(cross) < 1e-12
                and min(point_x, previous_x) <= x <= max(point_x, previous_x)
                and min(point_y, previous_y) <= y <= max(point_y, previous_y)
            ):
                return True
            if (point_y > y) != (previous_y > y):
                intersection = point_x + (previous_x - point_x) * (y - point_y) / (previous_y - point_y)
                if x < intersection:
                    inside = not inside
            previous_x, previous_y = point_x, point_y
    return inside


def _coordinates_in_bounds(latitude, longitude, bounds) -> bool:
    west, south, east, north, rings = bounds
    return (
        west <= longitude <= east
        and south <= latitude <= north
        and _contained(longitude, latitude, rings)
    )


@lru_cache(maxsize=8192)
def coordinates_in_us(latitude: float, longitude: float) -> bool:
    return any(
        _coordinates_in_bounds(latitude, longitude, bounds)
        for bounds in _bounds().values()
    )


def coordinates_in_state(latitude: float, longitude: float, state: str) -> bool:
    bounds = _bounds().get(state)
    return bounds is not None and _coordinates_in_bounds(latitude, longitude, bounds)


def is_us_state(state: str) -> bool:
    return state in _bounds()


def _resolve_coordinates(value: dict) -> ResolvedLocation:
    latitude, longitude = value.get("latitude"), value.get("longitude")
    if (
        set(value) != {"latitude", "longitude"}
        or type(latitude) not in {int, float}
        or type(longitude) not in {int, float}
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
        or not (math.isfinite(latitude) and math.isfinite(longitude))
    ):
        raise LocationError("INVALID_REQUEST", "Specify valid numeric latitude and longitude.")
    if not coordinates_in_us(latitude, longitude):
        raise LocationError("LOCATION_OUTSIDE_US", "Coordinates must be inside a U.S. state or Washington, DC.")
    return {
        "label": f"{latitude:.6f}, {longitude:.6f}",
        "method": "coordinates",
        "coordinates": {"latitude": float(latitude), "longitude": float(longitude)},
    }


def resolve_location(value: str | dict) -> ResolvedLocation:
    if isinstance(value, dict):
        return _resolve_coordinates(value)
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_PLACE_QUERY_LENGTH:
        raise LocationError("INVALID_REQUEST", "Specify a place name, optionally followed by a state, or coordinates.")

    name, separator, state = value.strip().partition(",")
    index = _geography()
    state_code = index.states.get(_normalize(state)) if separator else None
    if separator and state_code is None:
        raise LocationError("LOCATION_OUTSIDE_US", "Specify a U.S. state or Washington, DC after the comma.")

    candidates = [
        place for place in index.places.get(_normalize(name), ())
        if state_code is None or place.state == state_code
    ]
    if not candidates:
        raise LocationError("LOCATION_NOT_FOUND", f"No U.S. Census place matches {value.strip()!r}.")
    if len(candidates) > 1:
        alternatives = [place.resolved() for place in sorted(
            candidates, key=lambda place: (place.name, place.state, place.latitude, place.longitude)
        )]
        raise LocationError("LOCATION_AMBIGUOUS", "The place name matches multiple U.S. Census places.", alternatives)
    return candidates[0].resolved()
