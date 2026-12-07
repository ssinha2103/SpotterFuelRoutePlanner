import io
from decimal import Decimal
from time import monotonic
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings
from redis.exceptions import RedisError

from trips.errors import TripError
from trips.planner import road_graph
from trips.routing import OsrmRouter, RoadRoute, RoadTable, Snap, reserve_routing_slot


ORIGIN = (-87.63, 41.88)
DESTINATION = (-93.61, 41.60)


class RoutingTests(SimpleTestCase):
    def setUp(self):
        self.router = OsrmRouter("https://example.invalid", "spotter-test")

    def test_route_rejects_bad_snap_and_annotation_payloads(self):
        locations = [tuple(Decimal(str(value)) for value in point) for point in (ORIGIN, DESTINATION)]
        data = {
            "routes": [{
                "geometry": {"type": "LineString", "coordinates": locations},
                "distance": 804672,
                "duration": 30000,
                "legs": [{"distance": 804672, "annotation": {"distance": []}}],
            }],
            "waypoints": [None, {"location": locations[-1], "distance": 0}],
        }
        for snaps in (data["waypoints"], [{"location": p, "distance": 0} for p in locations]):
            data["waypoints"] = snaps
            with patch.object(self.router, "_call", return_value=data):
                with self.assertRaises(TripError) as result:
                    self.router.route((ORIGIN, DESTINATION), base=True)
            self.assertEqual(result.exception.code, "ROUTING_PROVIDER_ERROR")

    def test_bad_response_code_fails_as_typed_routing_error(self):
        with patch.object(self.router.opener, "open", return_value=io.BytesIO(b'{"code": []}')):
            with self.assertRaises(TripError) as result:
                self.router.table((ORIGIN, DESTINATION))
        self.assertEqual(result.exception.code, "ROUTING_PROVIDER_ERROR")
        self.assertEqual(self.router.calls, 1)

    def test_distinct_physical_points_with_shared_road_snap_are_not_zero_access(self):
        snap = Snap(ORIGIN, Decimal(0))
        end = Snap(DESTINATION, Decimal(0))
        base = RoadRoute((ORIGIN, DESTINATION), Decimal("20000"), Decimal("100"),
                         (Decimal("20000"),), (snap, end))
        table = RoadTable((
            (Decimal(0), Decimal(0), Decimal("20000")),
            (Decimal(0), Decimal(0), Decimal("20000")),
            (Decimal("20000"), Decimal("20000"), Decimal(0)),
        ), (snap, snap, end), (snap, snap, end))
        candidate = type("Candidate", (), {"progress": Decimal(0)})()
        graph, _ = road_graph(base, table, [candidate], [0, 1, 2])
        self.assertIsNone(graph[0][1])
        graph, _ = road_graph(base, table, [candidate], [0, 0, 2])
        self.assertEqual(graph[0][1], 0)

    @override_settings(OSRM_MIN_INTERVAL_MS=0)
    def test_public_router_uses_shared_one_second_slot_even_with_custom_interval(self):
        client = Mock()
        client.set.return_value = True
        with patch("trips.routing.shared_cache", return_value=client):
            reserve_routing_slot("https://routing.openstreetmap.de/routed-car", monotonic() + 2)
        client.set.assert_called_once_with("spotter:router:admission:routing.openstreetmap.de", "1", nx=True, px=1000)

    def test_shared_limiter_failure_stops_public_routing(self):
        client = Mock()
        client.set.side_effect = RedisError("unavailable")
        with patch("trips.routing.shared_cache", return_value=client), self.assertRaises(TripError) as error:
            reserve_routing_slot("https://routing.openstreetmap.de/routed-car", monotonic() + 2)
        self.assertEqual(error.exception.code, "ROUTING_UNAVAILABLE")
