"""Deterministic routing for three synthetic reviewer examples."""

from decimal import Decimal

from trips.corridor import distance_between
from trips.errors import TripError
from trips.routing import RoadRoute, RoadTable, Snap


MILE = Decimal("1609.344")
CHICAGO = (-87.6298, 41.8781)
SALT_LAKE = (-111.8910, 40.7608)
MILWAUKEE = (-87.9065, 43.0389)
DES_MOINES = (-93.6091, 41.6005)

EXAMPLES = (
    (
        (CHICAGO, 0),
        ((-90.5776, 41.5236), 172),
        ((-93.6091, 41.6005), 335),
        ((-95.9345, 41.2565), 450),
        ((-99.0830, 40.6993), 620),
        ((-100.7654, 41.1403), 705),
        ((-103.9672, 41.1448), 875),
        ((-104.8202, 41.1400), 930),
        ((-107.2387, 41.7911), 1080),
        ((-109.2029, 41.5875), 1200),
        ((-110.9632, 41.2683), 1315),
        (SALT_LAKE, 1400),
    ),
    ((CHICAGO, 0), ((-87.7829, 42.3605), 35), (MILWAUKEE, 93)),
    (
        (CHICAGO, 0),
        ((-89.3560, 41.3275), 100),
        ((-90.5776, 41.5236), 160),
        (DES_MOINES, 300),
    ),
)


class FixtureRouter:
    name = "synthetic-fixture"
    calls = 0

    def __init__(self, origin, destination):
        self.shape = ()
        for route in EXAMPLES:
            start, stop = route[0], route[-1]
            if distance_between(start[0], origin) < 30_000 and distance_between(stop[0], destination) < 30_000:
                self.shape = ((origin, 0), *route[1:-1], (destination, stop[1]))
                break
            if distance_between(stop[0], origin) < 30_000 and distance_between(start[0], destination) < 30_000:
                reverse = tuple((point, stop[1] - mile) for point, mile in reversed(route[1:-1]))
                self.shape = ((origin, 0), *reverse, (destination, stop[1]))
                break
        self.positions = dict(self.shape)

    def _index(self, point):
        try:
            return self.positions[point]
        except KeyError as exc:
            raise TripError(422, "NO_ROAD_ROUTE", "This trip is outside the synthetic examples. Try Chicago, IL to Salt Lake City, UT or use live mode.") from exc

    def table(self, points):
        distances = tuple(tuple(
            abs(self._index(target) - self._index(source)) * MILE
            if source in self.positions and target in self.positions else None
            for target in points
        ) for source in points)
        waypoints = tuple(Snap(point, Decimal(0)) for point in points)
        return RoadTable(distances, waypoints, waypoints)

    def route(self, points, *, base=False, hints=()):
        legs = tuple(abs(self._index(right) - self._index(left)) * MILE
                     for left, right in zip(points, points[1:]))
        anchors = [self._index(point) for point in points]
        geometry = tuple(point for point, mile in self.shape if anchors[0] <= mile <= anchors[-1])
        miles = tuple(mile for _, mile in self.shape)
        distances = tuple((right - left) * MILE for left, right in zip(miles, miles[1:]))
        return RoadRoute(
            geometry, sum(legs, Decimal(0)), sum(legs, Decimal(0)) / MILE * 60,
            legs, tuple(Snap(point, Decimal(0)) for point in points), distances if base else (),
        )
