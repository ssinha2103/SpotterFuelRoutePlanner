"""Cover the plan cache's wire format, shared tier, and miss isolation."""

import gzip
import json
import zlib
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, override_settings
from redis.exceptions import RedisError

from trips.api import trip_plans
from trips.errors import TripError
from trips.plan_cache import LOCAL_TTL, PLAN_TTL, encode_plan, plan_lock, read_plan, save_plan


URL = "/api/v1/trip-plans"
ORIGIN = "Chicago, IL"
WARM_DESTINATION = "Milwaukee, WI"
COLD_DESTINATION = "Des Moines, IA"
OTHER_DESTINATION = "Rockford, IL"
RESULT = {
    "route": {"geometry": [[-87.62, 41.87]] * 100},
    "search": {"strategy": "direct"},
}


def request_plan(destination=WARM_DESTINATION, *, encoding="identity"):
    request = RequestFactory().post(
        URL,
        data={"origin": ORIGIN, "destination": destination},
        content_type="application/json",
        headers={"Accept-Encoding": encoding},
    )
    return trip_plans(request)


@override_settings(SPOTTER_MODE="fixture", SPOTTER_REDIS_URL="")
class PlanWireTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_single_gzip_stream_keeps_each_request_id_and_cold_call_count(self):
        with (
            patch("trips.api.catalog_version", return_value="test-catalog"),
            patch("trips.api.FixtureRouter", return_value=SimpleNamespace(calls=3)),
            patch("trips.api.make_plan", return_value=RESULT) as make_plan,
        ):
            cold = request_plan(encoding="gzip")
            warm = request_plan(encoding="gzip")
            warm_again = request_plan(encoding="gzip")

        make_plan.assert_called_once()
        results = []
        tails = []
        for response in (cold, warm, warm_again):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Encoding"], "gzip")
            self.assertEqual(int(response["Content-Length"]), len(response.content))
            self.assertIn("Accept-Encoding", response["Vary"])
            decoder = zlib.decompressobj(wbits=31)
            decoded = decoder.decompress(response.content)
            payload = json.loads(decoded)
            self.assertTrue(decoder.eof)
            self.assertEqual(decoder.unused_data, b"")
            self.assertEqual(decoded, gzip.decompress(response.content))
            self.assertEqual(payload["route"], RESULT["route"])
            # Skip the header, five stored-block bytes, and the dynamic prefix.
            prefix_size = len(('{"request_id":"' + payload["request_id"] + '",').encode())
            tails.append(response.content[15 + prefix_size:-8])
            results.append(payload)

        self.assertEqual([cold["X-Plan-Cache"], warm["X-Plan-Cache"]], ["MISS", "HIT"])
        self.assertEqual([result["search"]["routing_calls"] for result in results], [3, 0, 0])
        self.assertEqual(len({result["request_id"] for result in results}), 3)
        self.assertNotEqual(tails[0], tails[1])
        self.assertEqual(tails[1], tails[2])

    def test_gzip_q_zero_overrides_wildcard_and_warm_hits_bypass_encoding_and_lock(self):
        with (
            patch("trips.api.catalog_version", return_value="test-catalog"),
            patch("trips.api.make_plan", return_value=RESULT),
        ):
            first = request_plan(encoding="gzip")
            self.assertEqual(first["Content-Encoding"], "gzip")
            with (
                patch("trips.api.make_plan", side_effect=AssertionError("Warm request replanned")),
                patch("trips.api.encode_plan", side_effect=AssertionError("Warm request re-encoded the plan")),
                patch("trips.api.plan_lock", side_effect=AssertionError("Warm request entered the miss lock")),
            ):
                warm = request_plan(encoding="*;q=1, gzip;q=0")

        self.assertEqual(warm.status_code, 200)
        self.assertNotIn("Content-Encoding", warm)
        self.assertEqual(warm["X-Plan-Cache"], "HIT")
        self.assertEqual(json.loads(warm.content)["route"], RESULT["route"])
        self.assertEqual(json.loads(warm.content)["search"]["routing_calls"], 0)

    def test_same_key_coalesces_while_other_warm_and_cold_keys_finish(self):
        cold_entered = Event()
        exact_key_waiting = Event()
        allow_cold_finish = Event()
        computed = []

        def calculate(router, origin, destination, initial, price, version):
            label = destination["label"]
            computed.append(label)
            if label == COLD_DESTINATION:
                cold_entered.set()
                if not allow_cold_finish.wait(timeout=10):
                    raise AssertionError("Timed out waiting to release cold calculation")
            return RESULT

        def observe_lock(key):
            if cold_entered.is_set():
                exact_key_waiting.set()
            return plan_lock(key)

        with (
            patch("trips.api.catalog_version", return_value="test-catalog"),
            patch("trips.api.FixtureRouter", return_value=SimpleNamespace(calls=0)),
            patch("trips.api.make_plan", side_effect=calculate),
            patch("trips.api.plan_lock", side_effect=observe_lock),
            ThreadPoolExecutor(max_workers=4) as executor,
        ):
            self.assertEqual(request_plan()["X-Plan-Cache"], "MISS")
            try:
                cold = executor.submit(request_plan, COLD_DESTINATION)
                self.assertTrue(cold_entered.wait(timeout=3))
                duplicate = executor.submit(request_plan, COLD_DESTINATION)
                self.assertTrue(exact_key_waiting.wait(timeout=3))
                hot_response = executor.submit(request_plan).result(timeout=3)
                other_response = executor.submit(request_plan, OTHER_DESTINATION).result(timeout=3)
                self.assertFalse(duplicate.done())
                self.assertEqual(hot_response["X-Plan-Cache"], "HIT")
                self.assertEqual(other_response["X-Plan-Cache"], "MISS")
            finally:
                allow_cold_finish.set()
            first = cold.result(timeout=3)
            second = duplicate.result(timeout=3)

        self.assertEqual([first["X-Plan-Cache"], second["X-Plan-Cache"]], ["MISS", "HIT"])
        self.assertNotEqual(json.loads(first.content)["request_id"], json.loads(second.content)["request_id"])
        self.assertCountEqual(computed, [WARM_DESTINATION, COLD_DESTINATION, OTHER_DESTINATION])


@override_settings(SPOTTER_REDIS_URL="")
class SharedPlanCacheTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_shared_hit_promotes_only_for_remaining_ttl(self):
        body = encode_plan(RESULT)
        client = MagicMock()
        pipeline = client.pipeline.return_value.__enter__.return_value
        pipeline.get.return_value.pttl.return_value.execute.return_value = (body.gzip_tail, 1250)

        with (
            patch("trips.plan_cache.shared_cache", return_value=client),
            patch.object(cache, "set", wraps=cache.set) as write_local,
        ):
            self.assertEqual(read_plan("cached-plan"), (body, "SHARED"))
            self.assertEqual(read_plan("cached-plan"), (body, "HIT"))

        client.pipeline.assert_called_once_with(transaction=True)
        pipeline.get.assert_called_once_with("cached-plan")
        pipeline.get.return_value.pttl.assert_called_once_with("cached-plan")
        write_local.assert_called_once_with("cached-plan", body, timeout=1.25)

    def test_shared_value_with_no_remaining_ttl_is_a_miss(self):
        body = encode_plan(RESULT)
        client = MagicMock()
        pipeline = client.pipeline.return_value.__enter__.return_value
        pipeline.get.return_value.pttl.return_value.execute.return_value = (body.gzip_tail, 0)

        with (
            patch("trips.plan_cache.shared_cache", return_value=client),
            patch.object(cache, "set") as write_local,
        ):
            self.assertEqual(read_plan("cached-plan"), (None, "MISS"))
            write_local.assert_not_called()

    def test_shared_read_and_write_errors_leave_local_cache_usable(self):
        body = encode_plan(RESULT)
        client = MagicMock()
        client.pipeline.side_effect = RedisError("read unavailable")
        client.set.side_effect = RedisError("write unavailable")

        with (
            patch("trips.plan_cache.shared_cache", return_value=client),
            patch.object(cache, "set", wraps=cache.set) as write_local,
            self.assertLogs("trips.plan_cache", level="WARNING") as logs,
        ):
            self.assertEqual(read_plan("cached-plan"), (None, "MISS"))
            save_plan("cached-plan", body)
            self.assertEqual(read_plan("cached-plan"), (body, "HIT"))

        self.assertEqual(len(logs.records), 2)
        client.set.assert_called_once_with("cached-plan", body.gzip_tail, ex=PLAN_TTL)
        write_local.assert_called_once_with("cached-plan", body, timeout=LOCAL_TTL)

    def test_distributed_lock_error_fails_fast_and_does_not_leak_local_lock(self):
        client = MagicMock()
        client.lock.return_value.acquire.side_effect = RedisError("lock unavailable")
        with patch("trips.plan_cache.shared_cache", return_value=client):
            with self.assertRaises(TripError) as failure:
                with plan_lock("same-key"):
                    self.fail("The unavailable shared lock must prevent planning")

        self.assertEqual(failure.exception.status, 503)
        self.assertEqual(failure.exception.extra["retry_after"], "2")
        with plan_lock("same-key"):
            pass
