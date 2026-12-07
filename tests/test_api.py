import json
from pathlib import Path
from unittest.mock import patch

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings

from trips.errors import TripError
from trips.fixtures import CHICAGO, DES_MOINES, FixtureRouter


URL = "/api/v1/trip-plans"
ROOT = Path(__file__).resolve().parent / "fixtures"


def coordinate(point):
    return {"latitude": point[1], "longitude": point[0]}


class CountingRouter(FixtureRouter):
    """Exercises the API's accounting without using the public service."""

    name = "test-provider"

    def __init__(self, *_):
        super().__init__(CHICAGO, DES_MOINES)
        self.calls = 0

    def route(self, *args, **kwargs):
        self.calls += 1
        return super().route(*args, **kwargs)

    def table(self, *args, **kwargs):
        self.calls += 1
        return super().table(*args, **kwargs)


@override_settings(SPOTTER_MODE="fixture")
class TripApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("import_stations", prices=ROOT / "prices.csv",
                     coordinates=ROOT / "coordinates.csv", verbosity=0)

    def setUp(self):
        cache.clear()

    def post(self, origin=coordinate(CHICAGO), destination=coordinate(DES_MOINES), **extra):
        payload = {"origin": origin, "destination": destination, **extra}
        return self.client.post(URL, data=json.dumps(payload), content_type="application/json")

    def test_home_and_catalog_health(self):
        self.assertContains(self.client.get("/"), "Plan trip")
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ready"})

    def test_cached_direct_trip_still_has_a_distinct_request_id(self):
        first = self.post(starting_fuel_price_per_gallon_usd="3.20")
        self.assertEqual(first.status_code, 200, first.content)
        first = first.json()
        second = self.post(starting_fuel_price_per_gallon_usd="3.20").json()
        self.assertEqual(first["fuel_stops"], [])
        self.assertEqual(first["fuel"]["fuel_purchase_cost_usd"], "0.00")
        self.assertEqual(first["fuel"]["trip_fuel_cost_usd"], "96.00")
        self.assertEqual(first["fuel"]["fuel_consumed_gallons"], 30)
        self.assertEqual(first["search"]["strategy"], "direct")
        self.assertEqual(second["search"]["routing_calls"], 0)
        self.assertNotEqual(first["request_id"], second["request_id"])

    def test_empty_tank_priced_origin_and_savings_fixture(self):
        response = self.post(starting_fuel_gallons=0)
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(result["fuel"]["fuel_purchase_cost_usd"], "80.00")
        self.assertEqual(result["fuel"]["ending_fuel_gallons"], 0)
        self.assertEqual(result["route"]["legs"][0]["distance_miles"], 0)
        self.assertEqual([stop["trip_mile"] for stop in result["fuel_stops"]], [0, 100])
        self.assertEqual([stop["gallons_purchased"] for stop in result["fuel_stops"]], [10, 20])
        self.assertEqual([stop["subtotal_usd"] for stop in result["fuel_stops"]], ["40.00", "40.00"])
        self.assertEqual([feature["properties"]["kind"] for feature in result["map"]["features"]],
                         ["route", "origin", "destination", "fuel_stop", "fuel_stop"])

    def test_a_nearby_station_cannot_fuel_an_empty_truck(self):
        result = self.post(origin=coordinate((-87.62981, CHICAGO[1])), starting_fuel_gallons=0)
        self.assertEqual(result.status_code, 422, result.content)
        self.assertEqual(result.json()["code"], "FUEL_PLAN_UNAVAILABLE")

    def test_same_point_with_empty_tank(self):
        response = self.post(destination=coordinate(CHICAGO), starting_fuel_gallons=0)
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(result["route"]["legs"], [])
        self.assertEqual(result["search"]["strategy"], "same_location")
        self.assertEqual(result["search"]["routing_calls"], 0)

    def test_json_and_country_validation_precede_routing(self):
        for payload in [
            {"starting_fuel_gallons": True}, {"starting_fuel_gallons": "10"},
            {"starting_fuel_price_per_gallon_usd": None}, {"unused": 2},
            {"origin": {"latitude": True, "longitude": 5}},
        ]:
            with self.subTest(payload=payload), patch("trips.api.FixtureRouter") as router:
                result = self.post(**payload)
                self.assertEqual(result.status_code, 400)
                self.assertEqual(result.headers["Content-Type"], "application/problem+json")
                self.assertEqual(result.json()["code"], "INVALID_REQUEST")
                router.assert_not_called()
        result = self.post(origin={"latitude": 43.6532, "longitude": -79.3832})
        self.assertEqual(result.status_code, 422)
        self.assertEqual(result.json()["code"], "LOCATION_OUTSIDE_US")

    @override_settings(SPOTTER_MODE="live")
    def test_live_call_budget_and_warm_cache_using_recorded_ports(self):
        with patch("trips.api.OsrmRouter", CountingRouter):
            direct = self.post().json()
            self.assertEqual(direct["search"]["routing_calls"], 1)
            cache.clear()
            long_plan = self.post(starting_fuel_gallons=0)
            self.assertEqual(long_plan.status_code, 200, long_plan.content)
            self.assertEqual(long_plan.json()["search"]["routing_calls"], 3)
            self.assertEqual(self.post(starting_fuel_gallons=0).json()["search"]["routing_calls"], 0)

    @override_settings(SPOTTER_MODE="live")
    def test_timeout_is_reported_as_a_problem_and_not_cached(self):
        with patch("trips.api.OsrmRouter") as factory:
            router = factory.return_value
            router.calls = 1
            router.name = "fake"
            router.route.side_effect = TripError(504, "ROUTING_TIMEOUT", "Timed out")
            for _ in range(2):
                response = self.post()
                self.assertEqual(response.status_code, 504)
                self.assertEqual(response.json()["code"], "ROUTING_TIMEOUT")
            self.assertEqual(router.route.call_count, 2)
