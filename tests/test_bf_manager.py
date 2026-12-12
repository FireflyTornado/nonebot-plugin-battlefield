import asyncio
import json
import traceback
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import ValidationError

from nonebot_plugin_battlefield.bf1 import MAX_IN_FLIGHT, BF1Service
from nonebot_plugin_battlefield.bf1_bf_manager import BF_MANAGER_SOURCE, BFManagerPlayerProvider
from nonebot_plugin_battlefield.bf1_details import equipment_identity
from nonebot_plugin_battlefield.bf1_provider import PlayerScope
from nonebot_plugin_battlefield.bf_manager import BFManagerClient
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.gametools import Failure, GameToolsClient, GameToolsError

TEST_TOKEN = "example-test-token"
SCOPE = PlayerScope("bf1", "pc", BF_MANAGER_SOURCE)
FIXTURE = Path(__file__).with_name("fixtures") / "bf-manager-player.json"
PLAYER = "SamplePlayer"


def config(**options):
    defaults = {
        "battlefield_bf_manager_api_key": TEST_TOKEN,
        "battlefield_bf_manager_enabled": True,
    }
    return Config(**(defaults | options))


def positive_response(request):
    return httpx.Response(200, json={"value": 3})


class BFManagerClientTests(unittest.IsolatedAsyncioTestCase):
    def client(self, respond, **options):
        client = BFManagerClient(config(**options), transport=httpx.MockTransport(respond))
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_secret_config_and_trusted_origin(self):
        for origin in (
            "http://bfm.umrbotech.com",
            "https://bfm.umrbotech.com.example",
            "https://bfm.umrbotech.com:444",
            "https://name@bfm.umrbotech.com",
            "https://bfm.umrbotech.com/other",
            "https://bfm.umrbotech.com?token=" + TEST_TOKEN,
        ):
            with self.subTest(origin=origin.split("?")[0]), self.assertRaises(ValidationError) as e:
                config(battlefield_bf_manager_api_base_url=origin)
            self.assertNotIn(TEST_TOKEN, str(e.exception))
        self.assertNotIn(TEST_TOKEN, repr(config()))
        self.assertNotIn(TEST_TOKEN, config().model_dump_json())
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(302, headers={"Location": "https://elsewhere.example/"})

        client = self.client(
            respond, battlefield_bf_manager_api_base_url="https://bfm.umrbotech.com/api/v1"
        )
        with self.assertRaises(GameToolsError) as refused:
            await client.get_json("https://elsewhere.example/api/v1/bf1/players/1")
        self.assertIs(refused.exception.reason, Failure.FORBIDDEN)
        with self.assertRaises(GameToolsError):
            await client.get_json("bf1/players/1")
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].url.path, "/api/v1/bf1/players/1")
        self.assertEqual(requests[0].headers["X-API-Key"], TEST_TOKEN)

    async def test_http_errors_use_sanitized_reasons_and_no_retry(self):
        for status, failure in (
            (401, Failure.UNAUTHORIZED),
            (403, Failure.FORBIDDEN),
            (404, Failure.NOT_FOUND),
            (500, Failure.API_UNAVAILABLE),
            (502, Failure.API_UNAVAILABLE),
            (503, Failure.API_UNAVAILABLE),
        ):
            transport = AsyncMock(return_value=httpx.Response(status, json={"error": TEST_TOKEN}))
            client = self.client(transport)
            with self.subTest(status=status), self.assertRaises(GameToolsError) as caught:
                await client.get_json("bf1/players/1")
            self.assertIs(caught.exception.reason, failure)
            self.assertNotIn(TEST_TOKEN, str(caught.exception))
            transport.assert_awaited_once()

    async def test_limits_follow_retry_after_and_remaining_reset(self):
        mock = AsyncMock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "20"}),
                httpx.Response(
                    200, json={}, headers={"RateLimit-Remaining": "0", "RateLimit-Reset": "7"}
                ),
                httpx.Response(200, json={}),
            ]
        )
        client = self.client(mock)
        with patch("nonebot_plugin_battlefield.bf_manager.monotonic", return_value=10) as clock:
            with self.assertRaises(GameToolsError) as first:
                await client.get_json("bf1/players/1")
            self.assertIs(first.exception.reason, Failure.RATE_LIMITED)
            clock.return_value = 29
            self.assertTrue(client.rate_limited)
            with self.assertRaises(GameToolsError):
                await client.get_json("bf1/players/1")
            clock.return_value = 30
            await client.get_json("bf1/players/1")
            clock.return_value = 36
            self.assertTrue(client.rate_limited)
            clock.return_value = 37
            await client.get_json("bf1/players/1")
            self.assertEqual(mock.await_count, 3)

    async def test_minute_and_daily_local_limits_count_actual_requests(self):
        client = self.client(
            positive_response,
            battlefield_bf_manager_requests_per_minute=1,
            battlefield_bf_manager_requests_per_day=2,
        )
        with patch("nonebot_plugin_battlefield.bf_manager.monotonic", return_value=10) as clock:
            await client.get_json("bf1/players/1")
            clock.return_value = 69
            self.assertTrue(client.rate_limited)
            clock.return_value = 70
            await client.get_json("bf1/players/1")
            clock.return_value = 130
            self.assertTrue(client.rate_limited)
            clock.return_value = 86410
            self.assertFalse(client.rate_limited)

    async def test_bad_payload_and_echoed_secret_are_rejected(self):
        for body in (
            b"broken",
            b'{"v":NaN}',
            b'{"v":1e999}',
            b"[]",
            b"x" * (512 * 1024 + 1),
            json.dumps({"name": TEST_TOKEN}).encode(),
        ):
            with self.subTest(size=len(body)), self.assertRaises(GameToolsError) as caught:
                await self.client(lambda _, body=body: httpx.Response(200, content=body)).get_json(
                    "bf1/players/1"
                )
            self.assertIs(caught.exception.reason, Failure.INVALID_DATA)
            self.assertNotIn(TEST_TOKEN, str(caught.exception))

    async def test_timeout_and_transport_errors_are_redacted(self):
        async def delayed(request):
            await asyncio.sleep(1)
            return positive_response(request)

        def fails(_):
            raise httpx.ConnectError(TEST_TOKEN)

        for client, failure in (
            (self.client(delayed, battlefield_bf_manager_request_timeout=0.01), Failure.TIMEOUT),
            (self.client(fails), Failure.API_UNAVAILABLE),
        ):
            try:
                await client.get_json("bf1/players/1")
            except GameToolsError as caught:
                self.assertIs(caught.reason, failure)
                self.assertNotIn(TEST_TOKEN, "".join(traceback.format_exception(caught)))
            else:
                self.fail("expected failure")


class BFManagerProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sample = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.persona_id = self.sample["identity"]["persona_id"]
        self.calls = []
        self.headers = {}

    def respond(self, request):
        path = request.url.path
        self.calls.append(path)
        if path.endswith("/players/search"):
            payload = {"personas": [self.sample["identity"]]}
        elif "/players/" in path:
            payload = self.sample["identity"]
        elif path.endswith(("/weapons", "/vehicles")):
            payload = self.sample[path.rsplit("/", 1)[-1]]
        else:
            payload = self.sample["career"]
        return httpx.Response(200, json=payload, headers=self.headers)

    def provider(self, handler=None, **options):
        client = BFManagerClient(
            config(**options), transport=httpx.MockTransport(handler or self.respond)
        )
        provider = BFManagerPlayerProvider(client)
        self.addAsyncCleanup(provider.aclose)
        return provider

    async def test_career_mapping_uses_verified_name_and_distinct_counters(self):
        result = (await self.provider().fetch_player(SCOPE, PLAYER, "stats", "en-us")).result
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(result.player_name, PLAYER)
        self.assertEqual(
            (result.persona_id, result.platform, result.source),
            (self.persona_id, "pc", BF_MANAGER_SOURCE),
        )
        self.assertEqual((result.rounds_played, result.rounds_completed), (1814, 1110))
        self.assertEqual(
            (result.kills, result.deaths, result.vehicles_destroyed), (13733, 16837, 1758)
        )
        self.assertEqual((result.headshot_kills, result.seconds_played), (690, 1255462))
        self.assertAlmostEqual(result.accuracy_percent, 9.107478, places=5)
        self.assertAlmostEqual(result.headshot_percent, 5.024394, places=5)
        self.assertAlmostEqual(result.spm, self.sample["career"]["summary"]["sps"] * 60)

    async def test_missing_raw_counters_stay_unknown_and_explicit_zero_survives(self):
        raw = self.sample["career"]["raw"]
        raw.pop("c_av__de_g")
        raw.pop("c___shw_g")
        self.sample["career"]["summary"]["kills"] = raw["kills"] = 0
        stats = (
            await self.provider().fetch_player(SCOPE, self.persona_id, "stats", "en-us")
        ).result
        self.assertEqual(stats.kills, 0)
        self.assertIsNone(stats.vehicles_destroyed)
        self.assertIsNone(stats.accuracy_percent)

    async def test_weapons_keep_variants_accuracy_and_native_time(self):
        provider = self.provider()
        snapshot = await provider.fetch_player(SCOPE, self.persona_id, "weapons", "zh-tw")
        rows = snapshot.result.entries
        optical, trench = [row for row in rows if "LMR" in row.name]
        self.assertEqual(optical.image_url, trench.image_url)
        self.assertNotEqual(equipment_identity(optical), equipment_identity(trench))
        self.assertEqual(
            (trench.kills, trench.seconds_played, trench.reported_seconds), (1342, 81037, 81037.3)
        )
        self.assertAlmostEqual(trench.kpm, 1342 * 60 / 81037.3)
        self.assertEqual(optical.headshot_kills, 78)
        self.assertAlmostEqual(optical.headshot_percent, 78 * 100 / 756)
        self.assertTrue(any((row.accuracy_percent or 0) > 100 for row in rows))

    async def test_vehicles_keep_model_destroyed_rows_and_nulls(self):
        self.sample["vehicles"]["vehicles"] += [
            {"name": "Test Model", "kills": 0, "time_seconds": 0, "destroyed": None}
        ]
        response = await self.provider().fetch_player(SCOPE, self.persona_id, "vehicles", "zh-tw")
        rows = response.result.entries
        self.assertEqual(sum(row.destroyed for row in rows[:-1]), 653)
        self.assertEqual(sum(row.kills for row in rows[:-1]), 1994)
        self.assertEqual((rows[-1].kills, rows[-1].seconds_played), (0, 0))
        self.assertIsNone(rows[-1].destroyed)
        self.assertTrue(all(not row.is_category for row in rows))

    async def test_name_search_rejects_fuzzy_and_ambiguous_results(self):
        for candidates, failure in (
            ([{"display_name": "SamplePlayerr", "persona_id": self.persona_id}], Failure.NOT_FOUND),
            (
                [self.sample["identity"], self.sample["identity"] | {"persona_id": 2}],
                Failure.AMBIGUOUS_IDENTITY,
            ),
            ([self.sample["identity"] | {"platform": "ps4"}], Failure.IDENTITY_MISMATCH),
        ):
            mock = AsyncMock(return_value=httpx.Response(200, json={"personas": candidates}))
            with self.subTest(failure=failure), self.assertRaises(GameToolsError) as caught:
                await self.provider(mock).resolve_identity(SCOPE, PLAYER)
            self.assertIs(caught.exception.reason, failure)
            mock.assert_awaited_once()

    async def test_conflicting_pid_platform_and_invalid_stats_never_normalize(self):
        provider = self.provider()
        with self.assertRaises(GameToolsError) as caught:
            await provider.resolve_identity(PlayerScope("bf1", "ps4", BF_MANAGER_SOURCE), PLAYER)
        self.assertIs(caught.exception.reason, Failure.UNSUPPORTED)
        self.assertEqual(self.calls, [])
        self.sample["career"]["summary"]["persona_id"] += 1
        with self.assertRaises(GameToolsError) as caught:
            await provider.fetch_player(SCOPE, self.persona_id, "stats", "zh-tw")
        self.assertIs(caught.exception.reason, Failure.IDENTITY_MISMATCH)
        self.sample["career"] = {"summary": {"persona_id": self.persona_id}}
        with self.assertRaises(GameToolsError) as caught:
            await provider.fetch_player(SCOPE, self.persona_id, "stats", "zh-tw")
        self.assertIs(caught.exception.reason, Failure.INVALID_DATA)

    def service(self, **options):
        gt_config = config(**options)
        client = GameToolsClient(
            gt_config,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, json={"id": self.persona_id, "userName": PLAYER, "kills": 4}
                )
            ),
        )
        bindings = AsyncMock()
        provider = self.provider()
        service = BF1Service(client, bindings, gt_config, shadow_provider=provider)
        self.addAsyncCleanup(service.aclose)
        return service

    async def test_shadow_is_disabled_by_default_and_does_not_use_bindings(self):
        disabled = self.service(battlefield_bf_manager_enabled=False)
        with self.assertRaises(GameToolsError):
            await disabled.shadow_query(PLAYER, "stats")
        default = await disabled.get_stats(PLAYER)
        self.assertEqual(default.source, "GameTools")
        self.assertEqual(self.calls, [])
        service = self.service(battlefield_bf_manager_cache_ttl=60)
        shadow = await service.shadow_query(PLAYER, "stats")
        self.assertIs(shadow, await service.shadow_query(self.persona_id, "stats"))
        self.assertEqual(len(self.calls), 3)
        actual = await service.get_stats(PLAYER)
        self.assertEqual((actual.kills, shadow.kills), (4, 13733))
        service.bindings.lookup.assert_not_awaited()
        service.bindings.remember.assert_not_awaited()
        self.assertEqual((len(service._cache), len(service._shadow_cache)), (1, 1))

    async def test_shadow_default_ttl_zero_and_respects_no_store(self):
        service = self.service()
        await service.shadow_query(self.persona_id, "stats")
        await service.shadow_query(self.persona_id, "stats")
        self.assertEqual(len(self.calls), 4)
        self.assertFalse(service._shadow_cache)
        self.headers = {"Cache-Control": "no-store"}
        service = self.service(battlefield_bf_manager_cache_ttl=60)
        await service.shadow_query(PLAYER, "stats")
        self.assertFalse(service._shadow_cache)
        self.assertFalse(service._shadow_names)

    async def test_cache_expiry_uses_shortest_upstream_freshness(self):
        self.headers = {"Cache-Control": "max-age=10", "Age": "6"}
        service = self.service(battlefield_bf_manager_cache_ttl=60)
        with patch("nonebot_plugin_battlefield.bf1.monotonic", return_value=10) as clock:
            first = await service.shadow_query(self.persona_id, "stats")
            clock.return_value = 13
            self.assertIs(first, await service.shadow_query(self.persona_id, "stats"))
            clock.return_value = 14
            self.assertIsNot(first, await service.shadow_query(self.persona_id, "stats"))
        self.assertEqual(len(self.calls), 4)

    async def test_shadow_limit_does_not_stop_gametools(self):
        settings = config()
        mock = AsyncMock(return_value=httpx.Response(429, headers={"Retry-After": "60"}))
        transport = GameToolsClient(
            settings,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, json={"id": self.persona_id, "userName": PLAYER, "kills": 4}
                )
            ),
        )
        service = BF1Service(transport, None, settings, shadow_provider=self.provider(mock))
        self.addAsyncCleanup(service.aclose)
        for _ in range(2):
            with self.assertRaises(GameToolsError) as caught:
                await service.shadow_query(PLAYER, "stats")
            self.assertIs(caught.exception.reason, Failure.RATE_LIMITED)
        mock.assert_awaited_once()
        self.assertEqual((await service.get_stats(PLAYER)).kills, 4)

    async def test_global_slots_duplicate_cancellation_and_close(self):
        occupied = asyncio.Event()
        release = asyncio.Event()
        started = 0

        async def wait_for_slots():
            nonlocal started
            started += 1
            if started == MAX_IN_FLIGHT:
                occupied.set()
            await release.wait()

        async def gt(request):
            await wait_for_slots()
            pid = int(request.url.params["playerid"])
            return httpx.Response(200, json={"id": pid, "userName": PLAYER, "kills": 7})

        async def bf(request):
            if "/players/" in request.url.path:
                await wait_for_slots()
            return self.respond(request)

        settings = config()
        provider = self.provider(bf)
        service = BF1Service(
            GameToolsClient(settings, transport=httpx.MockTransport(gt)),
            None,
            settings,
            shadow_provider=provider,
        )
        self.addAsyncCleanup(service.aclose)
        ordinary = [asyncio.create_task(service.get_stats(i)) for i in range(1, MAX_IN_FLIGHT)]
        first = asyncio.create_task(service.shadow_query(self.persona_id, "stats"))
        await asyncio.wait_for(occupied.wait(), 2)
        second = asyncio.create_task(service.shadow_query(self.persona_id, "stats"))
        await asyncio.sleep(0)
        with self.assertRaises(GameToolsError) as caught:
            await service.get_stats(MAX_IN_FLIGHT + 1)
        self.assertIs(caught.exception.reason, Failure.BUSY)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertFalse(second.done())
        await service.aclose()
        for task in [second, *ordinary]:
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(service.client.http.is_closed)
        self.assertTrue(provider._client._http.is_closed)

    async def test_cancelled_waiter_leaves_shared_shadow_query_running(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def wait_for_release(request):
            if "/players/" in request.url.path:
                started.set()
                await release.wait()
            return self.respond(request)

        settings = config()
        service = BF1Service(
            GameToolsClient(settings, transport=httpx.MockTransport(positive_response)),
            None,
            settings,
            shadow_provider=self.provider(wait_for_release),
        )
        self.addAsyncCleanup(service.aclose)
        first = asyncio.create_task(service.shadow_query(self.persona_id, "stats"))
        await asyncio.wait_for(started.wait(), 2)
        waiter = asyncio.create_task(service.shadow_query(self.persona_id, "stats"))
        await asyncio.sleep(0)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        release.set()
        self.assertEqual((await waiter).persona_id, self.persona_id)
        self.assertEqual(len(self.calls), 2)
