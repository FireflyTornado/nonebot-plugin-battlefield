import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from nonebot_plugin_battlefield.bf1 import BF1Service, NoBinding, parse_stats
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.formatting import format_stats
from nonebot_plugin_battlefield.gametools import Failure, GameToolsClient, GameToolsError

USER = ("OneBot V11", "10001")
PAYLOAD = {
    "id": 1234567890123,
    "userName": "DemoPlayer",
    "rank": 80,
    "secondsPlayed": 3600,
    "timePlayed": "1:00:00",
    "kills": 120,
    "deaths": 80,
    "killDeath": 1.5,
    "killsPerMinute": 2.0,
    "scorePerMinute": 440.75,
    "winPercent": 51.84,
    "wins": 127,
    "loses": 118,
}


class StatsParserTests(unittest.TestCase):
    def test_partial_data_uses_only_valid_fields_and_calculations(self) -> None:
        partial = parse_stats(
            {
                "userName": "DemoPlayer",
                "timePlayed": "1 day, 0:00:00",
                "kills": 1440,
                "deaths": 720,
                "rank": True,
                "wins": 1,
                "loses": 3,
                "scorePerMinute": float("nan"),
            }
        )
        self.assertEqual(partial.seconds_played, 86400)
        self.assertEqual((partial.kd, partial.kpm, partial.win_percent), (2, 1, 25))
        self.assertIsNone(partial.rank)
        self.assertIsNone(partial.spm)
        text = format_stats(partial, "pc")
        self.assertIn("24 小时 0 分 0 秒", text)
        self.assertNotIn("等级", text)
        self.assertNotIn("SPM", text)

    def test_zero_totals_and_formatted_percent(self) -> None:
        stats = parse_stats({"kills": 0, "deaths": 0, "secondsPlayed": 0, "wins": 0, "loses": 0})
        self.assertIsNone(stats.kd)
        self.assertIsNone(stats.kpm)
        self.assertIsNone(stats.win_percent)
        self.assertIn("击杀 0", format_stats(stats, "pc"))
        self.assertEqual(parse_stats({"winPercent": "0.25%"}).win_percent, 0.25)


class BF1ServiceTests(unittest.IsolatedAsyncioTestCase):
    def make_service(self, handler, **config_values) -> BF1Service:
        config = Config(**config_values)
        client = GameToolsClient(config, transport=httpx.MockTransport(handler))
        self.bindings = AsyncMock()
        service = BF1Service(client, self.bindings, config)
        self.addAsyncCleanup(service.aclose)
        return service

    async def test_api_name_and_persona_parameters(self) -> None:
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json=PAYLOAD)

        service = self.make_service(
            respond, battlefield_api_base_url="https://example.test/api", battlefield_cache_ttl=0
        )
        by_name = await service.get_stats("DemoPlayer")
        by_id = await service.get_stats(1234567890123)
        self.assertEqual(by_name, by_id)
        self.assertEqual(by_name.player_name, "DemoPlayer")
        self.assertEqual(by_name.win_percent, 51.84)
        self.assertIn("胜率 51.84%", format_stats(by_name, "pc"))
        common = {"platform": "pc", "lang": "zh-tw", "format_values": "false"}
        self.assertEqual(dict(requests[0].url.params), common | {"name": "DemoPlayer"})
        self.assertEqual(dict(requests[1].url.params), common | {"playerid": "1234567890123"})
        self.assertEqual(requests[0].url.path, "/api/bf1/stats/")

    async def test_bound_and_explicit_account_selection(self) -> None:
        names = []

        def respond(request):
            names.append(request.url.params["name"])
            return httpx.Response(200, json=PAYLOAD | {"userName": names[-1]})

        service = self.make_service(respond)
        self.bindings.lookup.return_value = None
        with self.assertRaises(NoBinding):
            await service.stats_for(USER)
        self.assertEqual(names, [])
        self.bindings.lookup.return_value = ("BoundPlayer", None)
        await service.stats_for(USER)
        self.bindings.reset_mock()
        await service.stats_for(USER, "OtherPlayer")
        self.assertEqual(names, ["BoundPlayer", "OtherPlayer"])
        self.assertEqual(self.bindings.mock_calls, [])

    async def test_not_found_uses_one_identity_probe_without_caching_the_miss(self) -> None:
        calls = 0

        def respond(request):
            nonlocal calls
            calls += 1
            return httpx.Response(404, json={"errors": ["Player not found"]})

        service = self.make_service(respond)
        for expected_calls in (2, 4):
            with self.assertRaises(GameToolsError) as caught:
                await service.get_stats("MissingPlayer")
            self.assertIs(caught.exception.reason, Failure.NOT_FOUND)
            self.assertEqual(calls, expected_calls)

    async def test_timeout_has_one_retry_and_then_recovers(self) -> None:
        calls = 0

        def respond(request):
            nonlocal calls
            calls += 1
            if calls <= 2:
                raise httpx.ReadTimeout("mock timeout", request=request)
            return httpx.Response(200, json=PAYLOAD)

        service = self.make_service(respond)
        with self.assertRaises(GameToolsError) as caught:
            await service.get_stats("DemoPlayer")
        self.assertIs(caught.exception.reason, Failure.TIMEOUT)
        self.assertEqual(calls, 2)
        await service.get_stats("DemoPlayer")
        self.assertEqual(calls, 3)

    async def test_overall_attempt_timeout(self) -> None:
        async def respond(request):
            await asyncio.Event().wait()

        service = self.make_service(respond, battlefield_request_timeout=0.03)
        with self.assertRaises(GameToolsError) as caught:
            await asyncio.wait_for(service.get_stats("DemoPlayer"), timeout=2)
        self.assertIs(caught.exception.reason, Failure.TIMEOUT)

    async def test_rate_limit_cooldown_is_shared_between_names(self) -> None:
        responses = iter(
            [
                httpx.Response(429, headers={"Retry-After": "10"}),
                httpx.Response(200, json=PAYLOAD | {"userName": "OtherPlayer"}),
            ]
        )
        handler = AsyncMock(side_effect=lambda request: next(responses))
        service = self.make_service(handler)
        with patch("nonebot_plugin_battlefield.gametools.monotonic", return_value=100) as clock:
            for name in ("DemoPlayer", "OtherPlayer"):
                with self.assertRaises(GameToolsError) as caught:
                    await service.get_stats(name)
                self.assertIs(caught.exception.reason, Failure.RATE_LIMITED)
                self.assertEqual(handler.await_count, 1)
            clock.return_value = 110
            await service.get_stats("OtherPlayer")
        self.assertEqual(handler.await_count, 2)

    async def test_server_errors_retry_once_and_success_is_cached(self) -> None:
        handler = AsyncMock(
            side_effect=[
                httpx.Response(503),
                httpx.Response(502),
                httpx.Response(500),
                httpx.Response(200, json=PAYLOAD),
            ]
        )
        service = self.make_service(handler)
        with self.assertRaises(GameToolsError) as caught:
            await service.get_stats("DemoPlayer")
        self.assertIs(caught.exception.reason, Failure.API_UNAVAILABLE)
        self.assertEqual(handler.await_count, 2)
        await service.get_stats("DemoPlayer")
        await service.get_stats("DemoPlayer")
        self.assertEqual(handler.await_count, 4)

    async def test_bad_json_and_empty_stats_are_not_cached(self) -> None:
        handler = AsyncMock(
            side_effect=[
                httpx.Response(200, content=b"{broken"),
                httpx.Response(200, json=[]),
                httpx.Response(
                    200, json={"userName": "DemoPlayer", "id": PAYLOAD["id"], "rank": "unknown"}
                ),
                httpx.Response(200, content=b'{"kills": 0, "extra": NaN}'),
                httpx.Response(
                    200, json={"kills": 0, "userName": "DemoPlayer", "id": PAYLOAD["id"]}
                ),
            ]
        )
        service = self.make_service(handler)
        for expected_calls in (1, 2, 3, 4):
            with self.assertRaises(GameToolsError) as caught:
                await service.get_stats("DemoPlayer")
            self.assertIs(caught.exception.reason, Failure.INVALID_DATA)
            self.assertEqual(handler.await_count, expected_calls)
        stats = await service.get_stats("DemoPlayer")
        self.assertEqual(stats.kills, 0)
        self.assertEqual(stats.player_name, "DemoPlayer")

    async def test_cache_expires_at_ttl(self) -> None:
        handler = AsyncMock(
            side_effect=[
                httpx.Response(200, json=PAYLOAD),
                httpx.Response(200, json=PAYLOAD | {"rank": 81}),
            ]
        )
        service = self.make_service(handler, battlefield_cache_ttl=5)
        with patch("nonebot_plugin_battlefield.bf1.monotonic", return_value=10) as clock:
            self.assertEqual((await service.get_stats("DemoPlayer")).rank, 80)
            clock.return_value = 14.9
            self.assertEqual((await service.get_stats("DemoPlayer")).rank, 80)
            clock.return_value = 15
            self.assertEqual((await service.get_stats("DemoPlayer")).rank, 81)
        self.assertEqual(handler.await_count, 2)

    async def test_concurrent_requests_and_cancelled_waiter(self) -> None:
        finished = asyncio.Event()
        started = asyncio.Event()
        calls = 0

        async def respond(request):
            nonlocal calls
            calls += 1
            started.set()
            await finished.wait()
            return httpx.Response(200, json=PAYLOAD)

        service = self.make_service(respond, battlefield_cache_ttl=0)
        first = asyncio.create_task(service.get_stats("DemoPlayer"))
        await started.wait()
        followers = [asyncio.create_task(service.get_stats("DemoPlayer")) for _ in range(10)]
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        finished.set()
        stats = await asyncio.gather(*followers)
        self.assertTrue(all(result.player_name == "DemoPlayer" for result in stats))
        self.assertEqual(calls, 1)
        await service.get_stats("DemoPlayer")
        self.assertEqual(calls, 2)
