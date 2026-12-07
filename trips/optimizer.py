"""Optimize fuel purchases on a bounded, forward-only road graph."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction

METERS_PER_GALLON = Decimal("16093.44")
CAPACITY_GALLONS = Decimal(50)
CAPACITY_M = Decimal(804672)

_METERS_PER_GALLON = Fraction(METERS_PER_GALLON)
_CAPACITY = Fraction(CAPACITY_M)


@dataclass(frozen=True, slots=True)
class Leg:
    """A driven road leg between two consecutive logical waypoints."""

    from_index: int
    to_index: int
    distance_m: Decimal
    departure_gallons: Decimal
    arrival_gallons: Decimal


@dataclass(frozen=True, slots=True)
class Purchase:
    """A positive fuel purchase made at a priced waypoint."""

    index: int
    quantity_gallons: Decimal
    arrival_gallons: Decimal
    departure_gallons: Decimal
    price_usd: Decimal
    cost_usd: Decimal
    distance_from_start_m: Decimal


@dataclass(frozen=True, slots=True)
class Plan:
    """Fuel accounting replayed over a raw road-waypoint path."""

    path: tuple[int, ...]
    legs: tuple[Leg, ...]
    purchases: tuple[Purchase, ...]
    distance_m: Decimal
    consumed_gallons: Decimal
    purchased_gallons: Decimal
    ending_gallons: Decimal
    cost_usd: Decimal


@dataclass(frozen=True, slots=True)
class _RoadPath:
    distance: Fraction
    waypoints: tuple[int, ...]

    def rank(self) -> tuple[Fraction, int, tuple[int, ...]]:
        return self.distance, len(self.waypoints), self.waypoints


@dataclass(frozen=True, slots=True)
class _State:
    weighted_cost: Fraction
    distance: Fraction
    waypoints: tuple[int, ...]
    fills: tuple[tuple[int, Fraction], ...]

    def rank(
        self,
    ) -> tuple[Fraction, int, Fraction, int, tuple[int, ...], tuple[int, ...]]:
        return (
            self.weighted_cost,
            len(self.fills),
            self.distance,
            len(self.waypoints),
            self.waypoints,
            tuple(index for index, _ in self.fills),
        )


def _decimal(value: Fraction) -> Decimal:
    # Feasibility and ranking use exact fractions. Only output values need division.
    with localcontext() as context:
        context.prec = 50
        return Decimal(value.numerator) / Decimal(value.denominator)


def _gallons(meters: Fraction) -> Decimal:
    return _decimal(meters / _METERS_PER_GALLON)


def _shortest_paths(edges: list[dict[int, Fraction]]) -> list[dict[int, _RoadPath]]:
    """Compute forward road paths on one tank, retaining original waypoints."""
    closure: list[dict[int, _RoadPath]] = []
    for start in range(len(edges)):
        best = {start: _RoadPath(Fraction(0), (start,))}
        for current in range(start, len(edges)):
            prefix = best.get(current)
            if prefix is None:
                continue
            for target, leg in edges[current].items():
                distance = prefix.distance + leg
                if distance > _CAPACITY:
                    continue
                candidate = _RoadPath(distance, (*prefix.waypoints, target))
                previous = best.get(target)
                if previous is None or candidate.rank() < previous.rank():
                    best[target] = candidate
        del best[start]
        closure.append(best)
    return closure


def _save_state(states: dict[Fraction, _State], fuel: Fraction, state: _State) -> None:
    previous = states.get(fuel)
    if previous is None or state.rank() < previous.rank():
        states[fuel] = state


def _find_plan(
    paths: list[dict[int, _RoadPath]],
    prices: list[Fraction | None],
    starting_fuel: Fraction,
) -> _State | None:
    end = len(paths) - 1
    states: list[dict[Fraction, _State]] = [{} for _ in paths]
    for target, path in paths[0].items():
        can_stop = prices[target] is not None or target == end
        if can_stop and path.distance <= starting_fuel:
            states[target][starting_fuel - path.distance] = _State(
                Fraction(0), path.distance, path.waypoints, ()
            )

    for current in range(1, end):
        price = prices[current]
        if price is None or not states[current]:
            continue
        for target, path in paths[current].items():
            target_price = prices[target]
            if target_price is None and target != end:
                continue
            # Shifting fuel between consecutive purchases makes one of these
            # two departures optimal. Metric closure also lets us skip a buy.
            fill_tank = target_price is not None and price < target_price
            departure = _CAPACITY if fill_tank else path.distance
            for arrival, state in states[current].items():
                quantity = departure - arrival
                if quantity <= 0:
                    continue
                candidate = _State(
                    state.weighted_cost + quantity * price,
                    state.distance + path.distance,
                    (*state.waypoints, *path.waypoints[1:]),
                    (*state.fills, (current, departure)),
                )
                _save_state(states[target], departure - path.distance, candidate)

    return min(states[end].values(), key=_State.rank, default=None)


def _replay(
    state: _State,
    edges: list[dict[int, Fraction]],
    prices: list[Decimal | None],
    starting_fuel: Fraction,
    waypoint_ids: tuple[int, ...],
) -> Plan:
    fills = dict(state.fills)
    distance = purchased = Fraction(0)
    fuel = starting_fuel
    legs: list[Leg] = []
    purchases: list[Purchase] = []
    for current, target in zip(state.waypoints, state.waypoints[1:]):
        departure = fills.get(current, fuel)
        if current in fills:
            price = prices[current]
            quantity = departure - fuel
            if price is None or quantity <= 0 or departure > _CAPACITY:
                raise RuntimeError("Optimizer produced an invalid fuel purchase")
            purchases.append(
                Purchase(
                    index=waypoint_ids[current],
                    quantity_gallons=_gallons(quantity),
                    arrival_gallons=_gallons(fuel),
                    departure_gallons=_gallons(departure),
                    price_usd=price,
                    cost_usd=_decimal(quantity * Fraction(price) / _METERS_PER_GALLON),
                    distance_from_start_m=_decimal(distance),
                )
            )
            purchased += quantity
        leg = edges[current][target]
        fuel = departure - leg
        if fuel < 0:
            raise RuntimeError("Optimizer produced an infeasible road leg")
        legs.append(
            Leg(
                from_index=waypoint_ids[current],
                to_index=waypoint_ids[target],
                distance_m=_decimal(leg),
                departure_gallons=_gallons(departure),
                arrival_gallons=_gallons(fuel),
            )
        )
        distance += leg

    return Plan(
        path=tuple(waypoint_ids[index] for index in state.waypoints),
        legs=tuple(legs),
        purchases=tuple(purchases),
        distance_m=_decimal(distance),
        consumed_gallons=_gallons(distance),
        purchased_gallons=_gallons(purchased),
        ending_gallons=_gallons(fuel),
        cost_usd=_decimal(state.weighted_cost / _METERS_PER_GALLON),
    )


def _distance(value: Decimal) -> Fraction:
    if not value.is_finite() or value < 0:
        raise ValueError("Road distances must be finite and nonnegative")
    return Fraction(value)


def _solve(
    edges: list[dict[int, Fraction]],
    prices: list[Decimal | None],
    starting_gallons: Decimal,
    waypoint_ids: tuple[int, ...],
) -> Plan | None:
    if (
        not starting_gallons.is_finite()
        or not 0 <= starting_gallons <= CAPACITY_GALLONS
    ):
        raise ValueError("Starting gallons must be within the tank capacity")
    if prices[0] is not None or prices[-1] is not None:
        raise ValueError("Start and finish nodes must be unpriced")
    if any(
        price is not None and (not price.is_finite() or price < 0) for price in prices
    ):
        raise ValueError("Station prices must be finite and nonnegative")

    starting_fuel = Fraction(starting_gallons) * _METERS_PER_GALLON
    weighted_prices = [
        Fraction(price) if price is not None else None for price in prices
    ]
    state = _find_plan(_shortest_paths(edges), weighted_prices, starting_fuel)
    if state is None:
        return None
    return _replay(state, edges, prices, starting_fuel, waypoint_ids)


def optimize(
    distances: list[list[Decimal | None]],
    prices: list[Decimal | None],
    starting_gallons: Decimal,
) -> Plan | None:
    """Find the cheapest purchase plan for an ordered, gated road matrix.

    Index 0 is the start and the last index is the destination. Only forward
    cells participate. A zero-distance edge, such as from the start to a
    colocated priced station, is valid. ``None`` marks an unavailable edge or
    an unpriced waypoint. Returns ``None`` when the destination is unreachable.
    At equal cost prefer fewer purchases, shorter travel, and fewer waypoints,
    using waypoint IDs to break any remaining ties.
    """
    size = len(prices)
    if size < 2 or len(distances) != size or any(len(row) != size for row in distances):
        raise ValueError("Expected a square distance matrix aligned with prices")

    edges = [
        {
            target: _distance(value)
            for target, value in enumerate(row)
            if target > source and value is not None
        }
        for source, row in enumerate(distances)
    ]
    return _solve(edges, prices, starting_gallons, tuple(range(size)))


def fixed_route(
    path: tuple[int, ...],
    distances: list[Decimal],
    prices: list[Decimal | None],
    starting_gallons: Decimal,
    *,
    purchasable: set[int] | None = None,
) -> Plan | None:
    """Re-optimize and replay a fixed itinerary using its actual road legs.

    ``prices`` is indexed by the original waypoint IDs in ``path``. When
    supplied, ``purchasable`` limits buying to that set of waypoint IDs.
    Other waypoints remain on the route as via points.
    """
    if len(path) < 2 or len(distances) != len(path) - 1:
        raise ValueError("Expected one road distance per consecutive waypoint pair")
    if len(set(path)) != len(path) or any(
        index < 0 or index >= len(prices) for index in path
    ):
        raise ValueError("Expected distinct, valid waypoint indices")

    route_prices = [
        prices[index] if purchasable is None or index in purchasable else None
        for index in path
    ]
    edges = [
        {position + 1: _distance(value)} for position, value in enumerate(distances)
    ]
    edges.append({})
    return _solve(edges, route_prices, starting_gallons, path)
