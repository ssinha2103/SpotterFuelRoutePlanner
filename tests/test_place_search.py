import json
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase

from trips.place_api import place_suggestions
from trips.places import LocationError, preload_geography, resolve_location, suggest_places


class PlaceSearchTests(SimpleTestCase):
    def test_popular_prefixes_rank_and_limit_results(self):
        chicago = suggest_places("c", limit=50)
        self.assertEqual(len(chicago), 8)
        self.assertEqual(chicago[0]["label"], "Chicago, IL")
        self.assertEqual(
            [place["label"] for place in suggest_places("san", limit=3)],
            ["San Antonio, TX", "San Diego, CA", "San Jose, CA"],
        )

    def test_limits_exact_name_to_the_requested_state(self):
        springfields = suggest_places("springfield")
        self.assertEqual(len(springfields), len({place["label"] for place in springfields}))
        self.assertIn("Springfield, IL", {place["label"] for place in springfields})
        self.assertIn("Springfield, MO", {place["label"] for place in springfields})
        for query in ("Springfield, Ill", "Springfield IL", "springfield Illinois"):
            with self.subTest(query=query):
                self.assertEqual([place["label"] for place in suggest_places(query)], ["Springfield, IL"])

    def test_common_aliases_and_canonical_labels_round_trip(self):
        for query, label in (
            ("NYC", "New York, NY"),
            ("SaInt Louis", "St. Louis, MO"),
            ("San José, California", "San Jose, CA"),
            ("San Fran, CA", "San Francisco, CA"),
            ("Philadelphia, Penn", "Philadelphia, PA"),
            ("washington dc", "Washington, DC"),
            ("Winston Salem, NC", "Winston-Salem, NC"),
        ):
            with self.subTest(query=query):
                suggestion = suggest_places(query)[0]
                self.assertEqual(suggestion["label"], label)
                self.assertEqual(suggestion, resolve_location(label))

    def test_same_label_coordinates_stay_distinct_and_flag_survives_limit(self):
        matches = suggest_places("Big Lake, MN")
        twins = [place for place in matches if place["label"] == "Big Lake, MN"]
        self.assertEqual(len(twins), 2)
        self.assertNotEqual(twins[0]["coordinates"], twins[1]["coordinates"])
        self.assertTrue(all(place["requires_coordinates"] for place in twins))
        self.assertTrue(suggest_places("Big Lake, MN", limit=1)[0]["requires_coordinates"])
        with self.assertRaises(LocationError) as error:
            resolve_location("Big Lake, MN")
        self.assertEqual(error.exception.code, "LOCATION_AMBIGUOUS")

    def test_no_results_for_invalid_or_unknown_queries(self):
        for query in ("", "   ", "$%@", ", IL", "z" * 129, "Chicago, Not A State", "Zzzzzxx"):
            with self.subTest(query=query):
                self.assertEqual(suggest_places(query), [])

    def test_api_works_offline_with_preloaded_geography(self):
        factory = RequestFactory()
        with patch("socket.create_connection", side_effect=AssertionError("network unavailable")):
            preload_geography()
            response = place_suggestions(factory.get("/api/v1/places", {"q": "Chicago, IL"}))
            empty = place_suggestions(factory.get("/api/v1/places"))
            refused = place_suggestions(factory.post("/api/v1/places", {"q": "Chicago"}))
        self.assertEqual(response.status_code, 200)
        suggestions = json.loads(response.content)["suggestions"]
        self.assertEqual(suggestions[0], resolve_location("Chicago, IL"))
        self.assertEqual(json.loads(empty.content), {"suggestions": []})
        self.assertEqual(refused.status_code, 405)
