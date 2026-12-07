from django.test import SimpleTestCase

from trips.places import LocationError, resolve_location


class PlacesTests(SimpleTestCase):
    def test_normalizes_state_and_preserves_city_labels(self):
        for value, label in (
            (" salt lake city, Utah ", "Salt Lake City, UT"),
            ("Honolulu, HI", "Honolulu, HI"),
            ("Nashville, TN", "Nashville, TN"),
            ("Indianapolis, Indiana", "Indianapolis, IN"),
            ("Washington, D.C.", "Washington, DC"),
        ):
            with self.subTest(value=value):
                result = resolve_location(value)
                self.assertEqual(result["label"], label)
                self.assertEqual(result["method"], "census_place")
                self.assertEqual(set(result["coordinates"]), {"latitude", "longitude"})

    def test_ambiguity_returns_resolved_alternatives(self):
        with self.assertRaises(LocationError) as error:
            resolve_location("Springfield")
        self.assertEqual(error.exception.code, "LOCATION_AMBIGUOUS")
        alternatives = error.exception.alternatives
        self.assertIn("Springfield, IL", {place["label"] for place in alternatives})
        self.assertIn("Springfield, MO", {place["label"] for place in alternatives})
        self.assertTrue(all(place["method"] == "census_place" for place in alternatives))

    def test_accepts_us_coordinates_and_rejects_canada(self):
        for latitude, longitude in ((41.8781, -87.6298), (61.2176, -149.8997), (21.3069, -157.8583)):
            with self.subTest(latitude=latitude):
                result = resolve_location({"latitude": latitude, "longitude": longitude})
                self.assertEqual(result["method"], "coordinates")
        with self.assertRaises(LocationError) as error:
            resolve_location({"latitude": 43.6532, "longitude": -79.3832})
        self.assertEqual(error.exception.code, "LOCATION_OUTSIDE_US")

    def test_handles_malformed_and_unknown_locations(self):
        for value, code in (
            ({"latitude": True, "longitude": -87.6298}, "INVALID_REQUEST"),
            ({"latitude": 41.8781, "longitude": -87.6298, "unexpected": True}, "INVALID_REQUEST"),
            ({"latitude": float("nan"), "longitude": -87.6298}, "INVALID_REQUEST"),
            ("Toronto, ON", "LOCATION_OUTSIDE_US"),
            ("No such American Place, IL", "LOCATION_NOT_FOUND"),
        ):
            with self.subTest(value=value), self.assertRaises(LocationError) as error:
                resolve_location(value)
            self.assertEqual(error.exception.code, code)
