"""Exercise continuous purchases against fixtures and an independent integer oracle."""

from decimal import Decimal
from random import Random
from unittest import TestCase

from trips.optimizer import CAPACITY_M, METERS_PER_GALLON, fixed_route, optimize

_METERS_PER_MILE = METERS_PER_GALLON / 10


def _matrix(
    size: int, edges_in_miles: dict[tuple[int, int], int]
) -> list[list[Decimal | None]]:
    matrix: list[list[Decimal | None]] = [[None] * size for _ in range(size)]
    for (source, destination), miles in edges_in_miles.items():
        matrix[source][destination] = miles * _METERS_PER_MILE
    return matrix


def _line(mileposts: tuple[int, ...]) -> list[list[Decimal | None]]:
    return _matrix(
        len(mileposts),
        {
            (source, target): mileposts[target] - mileposts[source]
            for source in range(len(mileposts))
            for target in range(source + 1, len(mileposts))
        },
    )


_OracleRank = tuple[int, int, int, int, tuple[int, ...], tuple[int, ...]]


def _exhaustive(
    edges: dict[tuple[int, int], int], prices: list[int | None], initial: int
) -> _OracleRank | None:
    """Check all integer purchase quantities and raw edges without metric closure.

    Every leg burns an integer number of gallons in these fixtures. For a
    fixed itinerary, the fuel inventory constraints admit an integer optimum
    with integer leg demands, capacity, and starting inventory.
    """
    capacity = 50
    size = len(prices)
    states: list[dict[int, _OracleRank]] = [{} for _ in prices]
    states[0][initial] = (0, 0, 0, 1, (0,), ())
    for source, price in enumerate(prices):
        for remaining, (cost, count, distance, size_so_far, path, stops) in states[source].items():
            departures = range(remaining, capacity + 1) if price is not None else (remaining,)
            for departure in departures:
                quantity = departure - remaining
                for target in range(source + 1, size):
                    miles = edges.get((source, target))
                    if miles is None or miles // 10 > departure:
                        continue
                    arrival = departure - miles // 10
                    candidate = (
                        cost + quantity * (price or 0),
                        count + (quantity > 0),
                        distance + miles,
                        size_so_far + 1,
                        (*path, target),
                        (*stops, source) if quantity else stops,
                    )
                    prior = states[target].get(arrival)
                    if prior is None or candidate < prior:
                        states[target][arrival] = candidate
    return min(states[-1].values(), default=None)


class OptimizerTests(TestCase):
    def test_full_tank_and_two_purchases(self) -> None:
        plan = optimize(
            _line((0, 450, 620, 780)), [None, Decimal(4), Decimal(3), None], Decimal(50)
        )
        assert plan is not None
        self.assertEqual(plan.path, (0, 1, 2, 3))
        self.assertEqual(plan.cost_usd, Decimal(96))
        self.assertEqual(plan.consumed_gallons, Decimal(78))
        self.assertEqual(plan.purchased_gallons, Decimal(28))
        self.assertEqual(plan.ending_gallons, Decimal(0))
        self.assertEqual([purchase.quantity_gallons for purchase in plan.purchases], [12, 16])
        self.assertEqual([purchase.arrival_gallons for purchase in plan.purchases], [5, 0])

    def test_empty_tank_can_purchase_at_a_colocated_origin_station(self) -> None:
        distances = _line((0, 0, 100, 300))
        prices = [None, Decimal(4), Decimal(2), None]
        plan = optimize(distances, prices, Decimal(0))
        assert plan is not None
        self.assertEqual(plan.cost_usd, Decimal(80))
        self.assertEqual(plan.legs[0].distance_m, Decimal(0))
        self.assertEqual(plan.purchases[0].distance_from_start_m, Decimal(0))
        self.assertEqual([purchase.quantity_gallons for purchase in plan.purchases], [10, 20])
        self.assertEqual([purchase.index for purchase in plan.purchases], [1, 2])
        self.assertEqual(plan.ending_gallons, Decimal(0))

        fixed = fixed_route(plan.path, [leg.distance_m for leg in plan.legs], prices, Decimal(0))
        self.assertEqual(fixed, plan)
        partial = optimize(distances, prices, Decimal(5))
        assert partial is not None
        self.assertEqual(partial.cost_usd, Decimal(60))

        distances[0][1] = Decimal("1e-40")
        self.assertIsNone(optimize(distances, prices, Decimal(0)))

    def test_exact_range_boundary(self) -> None:
        prices: list[Decimal | None] = [None, None]
        plan = optimize(_line((0, 500)), prices, Decimal(50))
        assert plan is not None
        self.assertEqual(plan.distance_m, CAPACITY_M)
        self.assertEqual(plan.ending_gallons, Decimal(0))
        self.assertEqual(plan.purchases, ())
        self.assertIsNone(optimize(_line((0, 501)), prices, Decimal(50)))
        self.assertIsNone(
            fixed_route(
                (0, 1, 2), [CAPACITY_M, Decimal("1e-40")], [None] * 3, Decimal(50)
            )
        )

    def test_metric_closure_retains_shorter_via_without_a_purchase(self) -> None:
        matrix = _matrix(
            5, {(0, 1): 400, (1, 2): 200, (1, 3): 500, (2, 3): 200, (3, 4): 100}
        )
        prices = [None, Decimal(4), Decimal(9), Decimal(3), None]
        plan = optimize(matrix, prices, Decimal(50))
        assert plan is not None
        self.assertEqual(plan.path, (0, 1, 2, 3, 4))
        self.assertEqual([purchase.index for purchase in plan.purchases], [1, 3])
        self.assertEqual(plan.cost_usd, Decimal(150))
        self.assertEqual(plan.legs[1].arrival_gallons, Decimal(20))
        self.assertEqual(plan.legs[2].departure_gallons, Decimal(20))

    def test_equal_distance_plan_omits_unneeded_waypoints(self) -> None:
        prices = [None, Decimal(4), Decimal(4), None]
        plan = optimize(_line((0, 400, 450, 700)), prices, Decimal(50))
        assert plan is not None
        self.assertEqual(plan.path, (0, 1, 3))
        self.assertEqual([purchase.index for purchase in plan.purchases], [1])
        self.assertEqual(plan.cost_usd, Decimal(80))

    def test_fixed_route_uses_verified_legs_and_optional_purchase_filter(self) -> None:
        prices = [None, Decimal(4), Decimal(2), None]
        waypoints = (0, 1, 2, 3)
        legs = [miles * _METERS_PER_MILE for miles in (0, 100, 210)]
        plan = fixed_route(waypoints, legs, prices, Decimal(0))
        assert plan is not None
        self.assertEqual(plan.cost_usd, Decimal(82))
        restricted = fixed_route(waypoints, legs, prices, Decimal(0), purchasable={1})
        assert restricted is not None
        self.assertEqual(restricted.path, waypoints)
        self.assertEqual(restricted.cost_usd, Decimal(124))
        self.assertEqual(restricted.legs[2].departure_gallons, Decimal(21))
        self.assertIsNone(fixed_route(waypoints, legs, prices, Decimal(0), purchasable={2}))

    def test_fractional_purchase_and_zero_mile_route(self) -> None:
        prices = [None, Decimal("3.125"), None]
        plan = optimize(_line((0, 0, 1)), prices, Decimal(0))
        assert plan is not None
        self.assertEqual(plan.purchases[0].quantity_gallons, Decimal("0.1"))
        self.assertEqual(plan.purchases[0].cost_usd, Decimal("0.3125"))
        same_location = optimize(_line((0, 0)), [None, None], Decimal(15))
        assert same_location is not None
        self.assertEqual(same_location.ending_gallons, Decimal(15))
        self.assertEqual(same_location.purchases, ())

    def test_validation(self) -> None:
        with self.assertRaises(ValueError):
            optimize([[]], [None], Decimal(50))
        with self.assertRaises(ValueError):
            optimize(_line((0, 30)), [None, None], Decimal("NaN"))
        with self.assertRaises(ValueError):
            optimize(_line((0, 30)), [Decimal(4), None], Decimal(50))
        with self.assertRaises(ValueError):
            optimize(_line((0, 0, 30)), [None, Decimal(-1), None], Decimal(0))
        with self.assertRaises(ValueError):
            optimize(_line((0, -1)), [None, None], Decimal(50))
        with self.assertRaises(ValueError):
            fixed_route((0, 1), [], [None, None], Decimal(50))
        with self.assertRaises(ValueError):
            fixed_route((0, 0), [Decimal(0)], [None, None], Decimal(50))

    def test_seeded_graphs_match_independent_exhaustive_oracle(self) -> None:
        random = Random(412)
        for case in range(120):
            size = random.randint(2, 7)
            initial = random.randint(0, 50)
            prices = [None, *[random.choice([1, 2, 3, 4, None]) for _ in range(size - 2)], None]
            edges = {
                (source, target): 10 * random.randint(0, 60)
                for source in range(size)
                for target in range(source + 1, size)
                if random.random() < 0.75
            }
            with self.subTest(case=case):
                expected = _exhaustive(edges, prices, initial)
                plan = optimize(
                    _matrix(size, edges),
                    [Decimal(price) if price is not None else None for price in prices],
                    Decimal(initial),
                )
                actual = (
                    (
                        plan.cost_usd,
                        len(plan.purchases),
                        plan.distance_m / _METERS_PER_MILE,
                        len(plan.path),
                        plan.path,
                        tuple(purchase.index for purchase in plan.purchases),
                    )
                    if plan is not None
                    else None
                )
                self.assertEqual(actual, expected)
