import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import SecretStr

from nonebot_plugin_battlefield.bf1 import MAX_IN_FLIGHT, BF1Service
from nonebot_plugin_battlefield.bf1_bf_manager import BFManagerPlayerProvider
from nonebot_plugin_battlefield.bf1_vehicles import MODEL_KEYS
from nonebot_plugin_battlefield.bf_manager import BFManagerClient
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.formatting import format_stats
from nonebot_plugin_battlefield.gametools import Failure, GameToolsClient, GameToolsError
from nonebot_plugin_battlefield.rendering.models import player_card

CASES = (
    ("0FC9GAL", "abc755464646", 1007935260872),
    ("HanYue_Mewo", "YSMIZUNeko", 1005759054622),
)
USER = ("OneBot V11", "123")
FIXTURES = Path(__file__).with_name("fixtures")
WEAPONS_PATH = "/api/v1/bf1/stats/{}/weapons"


def read_fixture(path):
    return json.loads((FIXTURES / path).read_text(encoding="utf-8"))


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.bfm = read_fixture("bf-manager-player.json")
        self.stats = read_fixture("bf1/stats.json")
        self.gt_weapons = read_fixture("bf1/weapons.json")

    def service(self, *, bf=None, gt=None, bindings=None, **options):
        config = Config(
            **{
                "battlefield_bf_manager_enabled": True,
                "battlefield_bf_manager_api_key": SecretStr("test-only-secret"),
                "battlefield_bf_manager_cache_ttl": 60,
            }
            | options
        )

        def recording(handler, source):
            async def respond(request):
                self.requests.append((source, request.url.path, dict(request.url.params)))
                response = handler(request)
                return await response if asyncio.iscoroutine(response) else response

            return httpx.MockTransport(respond)

        bfm_client = BFManagerClient(config, transport=recording(bf or self.bf_reply, "BFM"))
        gt_client = GameToolsClient(config, transport=recording(gt or self.gt_reply, "GT"))
        provider = BFManagerPlayerProvider(bfm_client)
        self.addAsyncCleanup(provider.aclose)
        service = BF1Service(gt_client, bindings, config, bf_manager_provider=provider)
        self.addAsyncCleanup(service.aclose)
        return service

    def bf_reply(self, request):
        _, _, _, _, kind, tail, *extra = request.url.path.split("/")
        if kind == "players" and tail == "search":
            name = request.url.params["name"]
            personas = [
                {"persona_id": pid, "display_name": new if name == "abc755464646" else name}
                for new, old, pid in CASES
                if name.casefold() in (new.casefold(), old.casefold())
            ]
            return httpx.Response(200, json={"personas": personas})
        pid = int(tail)
        if kind == "players":
            name = next(new for new, _, identifier in CASES if identifier == pid)
            return httpx.Response(200, json={"persona_id": pid, "display_name": name})
        if extra:
            data = self.bfm[extra[0]] | {"persona_id": pid}
        else:
            data = self.bfm["career"] | {
                "summary": self.bfm["career"]["summary"] | {"persona_id": pid}
            }
        return httpx.Response(200, json=data)

    def gt_reply(self, request):
        path, params = request.url.path, request.url.params
        name = params.get("name")
        if name is not None:
            player = next((case for case in CASES if case[1] == name), None)
            if player is None:
                return httpx.Response(404)
            _, old, pid = player
        else:
            pid = int(params["playerid"])
            old = next((old for _, old, identifier in CASES if identifier == pid), "FixturePlayer")
        identity = {"id": pid, "userName": old, "platform": params["platform"]}
        if path == "/bf1/player/":
            return httpx.Response(200, json=identity)
        if path == "/bf1/weapons/":
            return httpx.Response(200, json=self.gt_weapons | identity)
        if path == "/bf1/vehicles/":
            return httpx.Response(200, json=read_fixture("bf1/vehicles.json") | identity)
        if path == "/bf1/all/":
            return httpx.Response(200, json=read_fixture("bf1/all.json") | identity)
        return httpx.Response(200, json=self.stats | identity)

    def paths(self):
        return [(source, path) for source, path, _ in self.requests]

    async def test_primary_order_and_result_cache_use_one_specialist_http(self):
        pid = CASES[0][2]
        for provider, source, path, display in (
            ("bf-manager", "BFM", f"/api/v1/bf1/stats/{pid}", "bf-manager"),
            ("gametools", "GT", "/bf1/stats/", "GameTools"),
        ):
            with self.subTest(provider=provider):
                self.requests.clear()
                service = self.service(battlefield_primary_provider=provider)
                first = await service.get_stats(pid)
                second = await service.get_stats(f"#{pid}")
                self.assertEqual(first, second)
                self.assertFalse(second.used_backup)
                self.assertIn(display, format_stats(second, "pc"))
                self.assertEqual(self.paths(), [(source, path)])

    async def test_history_cases_name_routes_and_pid_binding_compatibility(self):
        bindings = AsyncMock()
        for new, old, pid in CASES:
            with self.subTest(player=new):
                service = self.service(bindings=bindings)
                self.requests.clear()
                cold = await service.query_for(None, "weapons", new)
                self.assertEqual((cold.player_name, cold.persona_id), (new, pid))
                self.assertEqual(
                    self.paths(),
                    [
                        ("BFM", "/api/v1/bf1/players/search"),
                        ("BFM", f"/api/v1/bf1/players/{pid}"),
                        ("BFM", WEAPONS_PATH.format(pid)),
                    ],
                )
                self.requests.clear()
                hot = await service.query_for(None, "vehicles", new)
                self.assertEqual(hot.player_name, new)
                self.assertEqual(self.paths(), [("BFM", f"/api/v1/bf1/stats/{pid}/vehicles")])
                self.requests.clear()
                historic = await service.get_stats(old)
                self.assertEqual(historic.persona_id, pid)
                if old == "abc755464646":
                    self.assertTrue(historic.used_backup)
                    self.assertEqual(
                        self.paths(),
                        [
                            ("BFM", "/api/v1/bf1/players/search"),
                            ("GT", "/bf1/player/"),
                            ("GT", "/bf1/stats/"),
                        ],
                    )
                    self.assertEqual(self.requests[-1][2]["playerid"], str(pid))
                else:
                    self.assertEqual(historic.player_name, new)
                    self.assertEqual(len(self.requests), 3)
                bound_service = self.service(bindings=bindings)
                bindings.lookup.return_value = (old, pid)
                self.requests.clear()
                self.assertEqual((await bound_service.stats_for(USER)).persona_id, pid)
                self.assertEqual(self.paths(), [("BFM", f"/api/v1/bf1/stats/{pid}")])
        bindings.remember.assert_not_awaited()

    async def test_identity_ambiguity_conflicting_pid_and_null_platform_stop(self):
        new, _, pid = CASES[0]
        for body, reason in (
            (
                {"personas": [{"persona_id": i, "display_name": new} for i in (pid, pid + 1)]},
                Failure.AMBIGUOUS_IDENTITY,
            ),
            ({"summary": {"persona_id": pid + 1}}, Failure.IDENTITY_MISMATCH),
            ({"summary": {"persona_id": pid}, "platform": None}, Failure.IDENTITY_MISMATCH),
        ):
            service = self.service(bf=lambda _, body=body: httpx.Response(200, json=body))
            self.requests.clear()
            with self.assertRaises(GameToolsError) as error:
                await service.get_stats(new if "personas" in body else pid)
            self.assertIs(error.exception.reason, reason)
            self.assertEqual(len(self.requests), 1)
            self.assertEqual(self.requests[0][0], "BFM")

    async def test_fuzzy_name_never_becomes_selector(self):
        pid = CASES[0][2]
        service = self.service(
            bf=lambda _: httpx.Response(
                200, json={"personas": [{"persona_id": pid, "display_name": "SimilarPlayer"}]}
            )
        )
        with self.assertRaises(GameToolsError) as error:
            await service.get_stats("SimilarPlaye")
        self.assertIs(error.exception.reason, Failure.NOT_FOUND)
        self.assertEqual(
            self.paths(), [("BFM", "/api/v1/bf1/players/search"), ("GT", "/bf1/player/")]
        )

    async def test_capability_bypass_and_incomplete_aggregate_has_no_second_request(self):
        pid = CASES[0][2]
        service = self.service(
            gt=lambda request: (
                self.gt_reply(request)
                if request.url.path != "/bf1/all/"
                else httpx.Response(200, json={"id": pid})
            )
        )
        with self.assertRaises(GameToolsError) as error:
            await service.aggregate_or_stats_for(None, pid)
        self.assertIs(error.exception.reason, Failure.INVALID_DATA)
        service.platform = "ps4"
        result = await service.get_stats(pid)
        self.assertEqual(
            (result.platform, result.source, result.used_backup), ("ps4", "GameTools", False)
        )
        self.assertEqual(self.paths(), [("GT", "/bf1/all/"), ("GT", "/bf1/stats/")])
        self.assertEqual(self.requests[1][2]["platform"], "ps4")

    async def test_missing_credentials_use_legacy_gametools(self):
        config = Config(battlefield_bf_manager_enabled=True)
        client = GameToolsClient(config, transport=httpx.MockTransport(self.gt_reply))
        service = BF1Service(client, None, config)
        self.addAsyncCleanup(service.aclose)
        self.assertFalse(service.uses_provider_routing)
        self.assertEqual((await service.get_stats(CASES[0][2])).source, "GameTools")

    async def test_auth_backoff_and_429_skip_only_one_source_until_recovery(self):
        pid = CASES[0][2]
        for status, cooldown in ((401, 300), (403, 300), (429, 12)):
            with self.subTest(status=status):
                state = {"status": status}

                def reply(request, state=state):
                    if state["status"] == 200:
                        return self.bf_reply(request)
                    return httpx.Response(state["status"], headers={"Retry-After": "12"})

                self.requests.clear()
                with (
                    patch(
                        "nonebot_plugin_battlefield.gametools.monotonic", return_value=500
                    ) as gt_clock,
                    patch(
                        "nonebot_plugin_battlefield.bf_manager.monotonic", return_value=500
                    ) as bf_clock,
                ):
                    service = self.service(bf=reply, battlefield_cache_ttl=0)
                    first = await service.get_stats(pid)
                    self.assertTrue(first.used_backup)
                    self.assertTrue(player_card(first).identity.used_backup)
                    self.assertIn("GameTools（备用）", format_stats(first, "pc"))
                    self.assertEqual(len(self.requests), 2)
                    self.assertTrue((await service.get_stats(pid)).used_backup)
                    self.assertEqual([row[0] for row in self.requests], ["BFM", "GT", "GT"])
                    gt_clock.return_value += cooldown
                    bf_clock.return_value += cooldown
                    state["status"] = 200
                    self.assertEqual((await service.get_stats(pid)).source, "bf-manager")
                    self.assertEqual([row[0] for row in self.requests], ["BFM", "GT", "GT", "BFM"])

    async def test_gametools_primary_429_does_not_block_bf_manager(self):
        pid = CASES[0][2]
        service = self.service(
            gt=lambda _: httpx.Response(429, headers={"Retry-After": "20"}),
            battlefield_primary_provider="gametools",
            battlefield_bf_manager_cache_ttl=0,
        )
        for _ in range(2):
            result = await service.get_stats(pid)
            self.assertEqual((result.source, result.used_backup), ("bf-manager", True))
        self.assertEqual([request[0] for request in self.requests], ["GT", "BFM", "BFM"])

    async def test_cached_backup_does_not_pin_source_and_new_name_keeps_verified_pid(self):
        current, _, pid = CASES[1]
        fail = True

        def bf(request):
            if fail and "/stats/" in request.url.path:
                return httpx.Response(502)
            return self.bf_reply(request)

        service = self.service(bf=bf)
        first = await service.get_stats(current)
        self.assertEqual(
            (first.persona_id, first.source, first.used_backup), (pid, "GameTools", True)
        )
        self.assertEqual(self.requests[-1][2]["playerid"], str(pid))
        self.assertEqual(len(self.requests), 4)
        fail = False
        second = await service.get_stats(pid)
        self.assertEqual(
            (second.persona_id, second.source, second.used_backup), (pid, "bf-manager", False)
        )
        self.assertEqual(self.paths()[-1], ("BFM", f"/api/v1/bf1/stats/{pid}"))
        self.assertEqual(len(self.requests), 5)

    async def test_retryable_failures_never_generate_a_third_specialist_http(self):
        pid = CASES[0][2]

        def timeout(request):
            raise httpx.ReadTimeout("sample timeout", request=request)

        for bf in (timeout, lambda _: httpx.Response(503), lambda _: httpx.Response(200, json={})):
            with self.subTest(primary=bf):
                self.requests.clear()
                service = self.service(bf=bf, gt=lambda _: httpx.Response(502))
                with self.assertRaises(GameToolsError):
                    await service.get_stats(pid)
                self.assertEqual(
                    self.paths(), [("BFM", f"/api/v1/bf1/stats/{pid}"), ("GT", "/bf1/stats/")]
                )
        self.requests.clear()
        service = self.service(gt=timeout, battlefield_primary_provider="gametools")
        self.assertTrue((await service.get_stats(pid)).used_backup)
        self.assertEqual([request[0] for request in self.requests], ["GT", "BFM"])

    async def test_zero_and_empty_are_valid_and_equipment_miss_falls_back_once(self):
        pid = CASES[0][2]

        def reply(request):
            if request.url.path.endswith("/weapons"):
                return httpx.Response(200, json={"persona_id": pid, "weapons": []})
            return httpx.Response(
                200, json={"summary": {"persona_id": pid, "kills": 0, "deaths": 0}}
            )

        service = self.service(bf=reply)
        stats = await service.get_stats(pid)
        self.assertEqual((stats.kills, stats.deaths, stats.source), (0, 0, "bf-manager"))
        listing = await service.query_for(None, "weapons", pid)
        self.assertEqual(listing.entries, ())
        self.assertEqual(len(self.requests), 2)
        one = await service.query_for(None, "weapons", pid, equipment_name="Wex")
        self.assertTrue(one.used_backup)
        self.assertEqual(self.paths()[-1], ("GT", "/bf1/weapons/"))
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.requests[-1][2]["lang"], "en-us")
        self.assertFalse((await service.query_for(None, "weapons", pid)).used_backup)

    async def test_burton_aliases_match_distinct_variants_and_duplicates_do_not_fallback(self):
        pid = CASES[0][2]
        for name in ("Burton LMR Optical", "波頓 LMR（戰壕）", "伯顿 LMR（瞄准镜）"):
            with self.subTest(name=name):
                service = self.service()
                self.requests.clear()
                result = await service.query_for(None, "weapons", pid, equipment_name=name)
                self.assertEqual(result.source, "bf-manager")
                self.assertIsNotNone(player_card(result, name=name))
                self.assertEqual(self.paths(), [("BFM", WEAPONS_PATH.format(pid))])
        self.requests.clear()
        weapons = {"persona_id": pid, "weapons": [{"name": "Burton LMR Optical", "kills": 1}] * 2}
        service = self.service(bf=lambda _: httpx.Response(200, json=weapons))
        result = await service.query_for(None, "weapons", pid, equipment_name="Burton LMR Optical")
        self.assertIsNone(player_card(result, name="Burton LMR Optical"))
        self.assertEqual(self.paths(), [("BFM", WEAPONS_PATH.format(pid))])

    async def test_incomplete_model_roster_falls_back_to_complete_categories(self):
        pid = CASES[0][2]
        roster = [
            {
                "vehicleName": f"Model {index}",
                "kills": 0,
                "destroyed": 0,
                "timeIn": 0,
                "image": f"https://eaassets-a.akamaihd.net/a/{asset}",
            }
            for index, asset in enumerate(sorted(MODEL_KEYS))
        ]
        service = self.service(
            gt=lambda _: httpx.Response(
                200,
                json={"id": pid, "userName": "FixturePlayer", "vehicles": roster},
            )
        )
        result = await service.query_for(None, "vehicles", pid, by_category=True)
        self.assertEqual((result.source, result.used_backup), ("GameTools", True))
        self.assertTrue(all(row.is_category for row in result.entries))
        self.assertEqual(len(self.requests), 2)

    async def test_alias_profile_expiration_and_no_store(self):
        new, _, pid = CASES[0]
        with patch("nonebot_plugin_battlefield.bf1.monotonic", return_value=100) as clock:
            service = self.service(battlefield_bf_manager_cache_ttl=10)
            await service.query_for(None, "weapons", new)
            clock.return_value = 109
            self.assertEqual((await service.get_stats(pid)).player_name, new)
            clock.return_value = 110
            self.assertEqual((await service.get_stats(pid)).player_name, f"#{pid}")
            await service.query_for(None, "vehicles", new)
        self.assertEqual(sum(path.endswith("/players/search") for _, path, _ in self.requests), 2)

        def no_store(request):
            response = self.gt_reply(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        self.requests.clear()
        service = self.service(gt=no_store, battlefield_primary_provider="gametools")
        await service.get_stats(pid)
        await service.get_stats(pid)
        self.assertEqual(self.paths(), [("GT", "/bf1/stats/")] * 2)
        self.assertFalse(service._cache)

    async def test_global_slots_coalesce_during_failover_and_cancel_cleanly(self):
        primary_full = asyncio.Event()
        fail_primary = asyncio.Event()
        fallback_full = asyncio.Event()
        release = asyncio.Event()
        count = {"primary": 0, "fallback": 0}

        async def primary(_):
            count["primary"] += 1
            if count["primary"] == MAX_IN_FLIGHT:
                primary_full.set()
            await fail_primary.wait()
            return httpx.Response(500)

        async def fallback(request):
            count["fallback"] += 1
            if count["fallback"] == MAX_IN_FLIGHT:
                fallback_full.set()
            await release.wait()
            return self.gt_reply(request)

        service = self.service(bf=primary, gt=fallback)
        queries = [asyncio.create_task(service.get_stats(i)) for i in range(1, MAX_IN_FLIGHT + 1)]
        await asyncio.wait_for(primary_full.wait(), 2)
        duplicate = asyncio.create_task(service.get_stats(1))
        with self.assertRaises(GameToolsError) as error:
            await service.get_stats(MAX_IN_FLIGHT + 1)
        self.assertIs(error.exception.reason, Failure.BUSY)
        queries[0].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await queries[0]
        fail_primary.set()
        await asyncio.wait_for(fallback_full.wait(), 2)
        duplicate_fallback = asyncio.create_task(service.get_stats(1))
        await asyncio.sleep(0)
        release.set()
        self.assertTrue(
            all(
                row.used_backup
                for row in await asyncio.gather(*queries[1:], duplicate, duplicate_fallback)
            )
        )
        self.assertEqual(count, {"primary": MAX_IN_FLIGHT, "fallback": MAX_IN_FLIGHT})
        self.assertFalse(service._in_flight)
        await service.aclose()
        self.assertTrue(service.client.http.is_closed)

    async def test_last_waiter_cancellation_prevents_backup_and_close_cancels_active_route(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def primary(_):
            started.set()
            await release.wait()
            return httpx.Response(500)

        service = self.service(bf=primary)
        first = asyncio.create_task(service.get_stats(123))
        await asyncio.wait_for(started.wait(), 2)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        pending = tuple(service._in_flight.values())
        release.set()
        await asyncio.gather(*pending, return_exceptions=True)
        self.assertEqual(self.paths(), [("BFM", "/api/v1/bf1/stats/123")])
        self.assertFalse(service._routing)

        started.clear()
        release.clear()
        second = asyncio.create_task(service.get_stats(124))
        await asyncio.wait_for(started.wait(), 2)
        await service.aclose()
        with self.assertRaises(asyncio.CancelledError):
            await second
        self.assertFalse(service._routing)
        self.assertFalse(service._in_flight)
