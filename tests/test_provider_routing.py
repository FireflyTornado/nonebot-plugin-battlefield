import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from time import time
from unittest.mock import AsyncMock, patch

import httpx
from nonebot import logger
from pydantic import SecretStr

from nonebot_plugin_battlefield.bf1 import MAX_IN_FLIGHT, BF1Service
from nonebot_plugin_battlefield.bf1_bf_manager import BFManagerPlayerProvider
from nonebot_plugin_battlefield.bf1_servers import ServerQuery, ServerSearch, StatusQuery
from nonebot_plugin_battlefield.bf1_vehicles import MODEL_KEYS
from nonebot_plugin_battlefield.bf_manager import BFManagerClient
from nonebot_plugin_battlefield.bindings import BindingService
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.database import BindingDatabase, VerifiedBinding
from nonebot_plugin_battlefield.formatting import format_stats
from nonebot_plugin_battlefield.gametools import (
    Failure,
    FailureCause,
    GameToolsClient,
    GameToolsError,
)
from nonebot_plugin_battlefield.rendering.models import player_card
from nonebot_plugin_battlefield.server_formatting import format_server_result

CASES = (
    ("0FC9GAL", "abc755464646", 1007935260872),
    ("HanYue_Mewo", "YSMIZUNeko", 1005759054622),
)
USER = ("OneBot V11", "123")
FIXTURES = Path(__file__).with_name("fixtures")
WEAPONS_PATH = "/api/v1/bf1/stats/{}/weapons"
SERVER_PATH = "/api/v1/bf1/servers"
SERVER_SUMMARY = {
    "game_id": 12345,
    "server_id": 678,
    "name": "Fixture Server",
    "player_count": 0,
    "max_player_count": 64,
    "queue_count": 0,
    "region": "Asia",
    "map_display_name": "亞眠",
}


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
        path = request.url.path
        if path == SERVER_PATH:
            return httpx.Response(200, json={"items": [SERVER_SUMMARY]})
        if path == f"{SERVER_PATH}/12345":
            return httpx.Response(
                200,
                json={
                    "summary": SERVER_SUMMARY,
                    "settings": {"Misc": {"HUD": False}},
                    "map_rotation": [{"map_display_name": "亞眠"}],
                },
            )
        if path == "/api/v1/bf1/overview":
            return httpx.Response(
                200,
                json={
                    "available": True,
                    "players": {"total": 0, "asia": 0},
                    "servers": {"total": 0, "asia": 0},
                },
            )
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
                "summary": self.bfm["career"]["summary"] | {"persona_id": pid},
                "soldiers": [{"class": "scout", "kills": 0, "time_seconds": 302, "score": 120}],
                "modes": [
                    {"mode": "conquest", "wins": 2, "losses": 1, "score": 100, "win_rate": 2 / 3}
                ],
                "raw": self.bfm["career"]["raw"]
                | {
                    "c_sc__ks_g": 0,
                    "sc_scout": 120,
                    "c_mwin_mgc_roo_g": 2,
                    "c_mlos_mgc_roo_g": 1,
                    "sc_conquest": 100,
                },
            }
        return httpx.Response(200, json=data)

    def gt_reply(self, request):
        path, params = request.url.path, request.url.params
        if path == "/bf1/servers/":
            return httpx.Response(
                200, json={"servers": [{"gameId": "12345", "prefix": "Backup Server"}]}
            )
        if path == "/bf1/detailedserver/":
            return httpx.Response(
                200, json={"gameId": "12345", "prefix": "Backup Server", "rotation": []}
            )
        if path == "/bf1/status/":
            return httpx.Response(200, json={"regions": {"ALL": {"amounts": {"soldierAmount": 0}}}})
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
        if path == "/bf1/classes/":
            return httpx.Response(200, json=read_fixture("bf1/classes.json") | identity)
        if path == "/bf1/gamemode/":
            return httpx.Response(200, json=read_fixture("bf1/gamemode.json") | identity)
        return httpx.Response(200, json=self.stats | identity)

    def paths(self):
        return [(source, path) for source, path, _ in self.requests]

    async def verified_bindings(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        database = BindingDatabase(Path(temp.name) / "bindings.sqlite3")
        await database.initialize(verified_bindings=True)
        return BindingService(database)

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
                            ("GT", "/bf1/stats/"),
                        ],
                    )
                    self.assertEqual(self.requests[-1][2]["name"], old)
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
            self.paths(), [("BFM", "/api/v1/bf1/players/search"), ("GT", "/bf1/stats/")]
        )

    async def test_incomplete_dashboard_preserves_rankings_and_console_bypass(self):
        pid = CASES[0][2]
        service = self.service(
            bf=lambda _: httpx.Response(200, json={"summary": {"persona_id": pid}}),
            gt=lambda request: (
                self.gt_reply(request)
                if request.url.path != "/bf1/stats/" or request.url.params["platform"] != "pc"
                else httpx.Response(200, json={"id": pid})
            ),
        )
        result = await service.aggregate_or_stats_for(None, pid)
        self.assertFalse(result.career_available)
        self.assertTrue(result.weapons.data.entries)
        self.assertTrue(result.vehicles.data.entries)
        service.platform = "ps4"
        result = await service.get_stats(pid)
        self.assertEqual(
            (result.platform, result.source, result.used_backup), ("ps4", "GameTools", True)
        )
        self.assertCountEqual(
            self.paths(),
            [
                ("BFM", f"/api/v1/bf1/stats/{pid}"),
                ("BFM", f"/api/v1/bf1/stats/{pid}/weapons"),
                ("BFM", f"/api/v1/bf1/stats/{pid}/vehicles"),
                ("GT", "/bf1/stats/"),
                ("GT", "/bf1/weapons/"),
                ("GT", "/bf1/vehicles/"),
                ("GT", "/bf1/stats/"),
            ],
        )
        self.assertEqual(self.requests[-1][2]["platform"], "ps4")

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

    async def test_zero_and_empty_are_valid_including_exact_equipment_without_records(self):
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
        self.assertFalse(one.used_backup)
        self.assertEqual(one.entries, ())
        self.assertEqual(len(self.requests), 2)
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

    async def test_identity_and_profile_have_independent_ttls_with_no_stat_cache(self):
        name, _, pid = CASES[0]
        with patch("nonebot_plugin_battlefield.bf1.monotonic", return_value=100) as clock:
            service = self.service(
                battlefield_bf_manager_cache_ttl=0,
                battlefield_bf_manager_identity_cache_ttl=600,
                battlefield_bf_manager_profile_cache_ttl=1800,
            )
            initial = await service.query_for(None, "weapons", name)
            clock.return_value = 131
            self.assertEqual((await service.query_for(None, "vehicles", name)).player_name, name)
            clock.return_value = 699
            self.assertEqual((await service.get_stats(name)).player_name, name)
            self.assertEqual([row[0] for row in self.requests], ["BFM"] * 5)
            self.assertEqual(
                self.paths(),
                [
                    ("BFM", "/api/v1/bf1/players/search"),
                    ("BFM", f"/api/v1/bf1/players/{pid}"),
                    ("BFM", WEAPONS_PATH.format(pid)),
                    ("BFM", f"/api/v1/bf1/stats/{pid}/vehicles"),
                    ("BFM", f"/api/v1/bf1/stats/{pid}"),
                ],
            )
            self.assertFalse(service._shadow_cache)
            clock.return_value = 700
            self.assertEqual((await service.get_stats(pid)).player_name, name)
            self.assertEqual(len(self.requests), 6)
            after = await service.query_for(None, "weapons", name)
            self.assertEqual(len(self.requests), 9)
            self.assertGreater(after.queried_at, initial.queried_at)

    async def test_stat_cache_hit_leaves_original_snapshot_time_and_alias_expiry(self):
        name, _, pid = CASES[0]
        with patch("nonebot_plugin_battlefield.bf1.monotonic", return_value=100) as clock:
            service = self.service(
                battlefield_bf_manager_cache_ttl=60,
                battlefield_bf_manager_identity_cache_ttl=10,
            )
            first = await service.get_stats(name)
            clock.return_value = 109
            self.assertEqual((await service.get_stats(name)).queried_at, first.queried_at)
            self.assertEqual(len(self.requests), 3)
            clock.return_value = 110
            self.assertEqual((await service.get_stats(name)).queried_at, first.queried_at)
            self.assertEqual(
                self.paths()[-2:],
                [("BFM", "/api/v1/bf1/players/search"), ("BFM", f"/api/v1/bf1/players/{pid}")],
            )
            self.assertEqual(len(self.requests), 5)

    async def test_identity_origin_respects_cache_control_age_without_coupling_stat_cache(self):
        name, _, pid = CASES[0]

        def responder(request):
            response = self.bf_reply(request)
            if request.url.path.endswith("/search"):
                response.headers.update({"Cache-Control": "max-age=10", "Age": "7"})
            elif "/players/" in request.url.path:
                response.headers.update({"Cache-Control": "max-age=20"})
            return response

        with (
            patch("nonebot_plugin_battlefield.bf1.monotonic", return_value=100) as clock,
            patch("nonebot_plugin_battlefield.gametools.monotonic", side_effect=clock),
        ):
            service = self.service(
                bf=responder,
                battlefield_bf_manager_identity_cache_ttl=600,
                battlefield_bf_manager_profile_cache_ttl=1800,
            )
            first = await service.get_stats(name)
            clock.return_value = 102
            self.assertEqual((await service.query_for(None, "weapons", name)).player_name, name)
            self.assertEqual(len(self.requests), 4)
            clock.return_value = 103
            self.assertEqual((await service.get_stats(pid)).player_name, f"#{pid}")
            self.assertEqual(len(self.requests), 4)
            self.assertEqual((await service.get_stats(name)).queried_at, first.queried_at)
            self.assertEqual(len(self.requests), 6)

    async def test_reassigned_name_maps_to_new_player_only_after_fresh_identity(self):
        name = "ReusedPlayer"
        pid = 123

        def responder(request):
            if request.url.path.endswith("/search"):
                return httpx.Response(
                    200, json={"personas": [{"display_name": name, "persona_id": pid}]}
                )
            if "/players/" in request.url.path:
                return httpx.Response(200, json={"display_name": name, "persona_id": pid})
            return self.bf_reply(request)

        with patch("nonebot_plugin_battlefield.bf1.monotonic", return_value=100) as clock:
            service = self.service(
                bf=responder,
                battlefield_bf_manager_cache_ttl=0,
                battlefield_bf_manager_identity_cache_ttl=2,
            )
            self.assertEqual((await service.get_stats(name)).persona_id, 123)
            pid = 456
            clock.return_value = 102
            self.assertEqual((await service.get_stats(name)).persona_id, 456)
            self.assertEqual(
                [path for _, path in self.paths() if "/players/" in path],
                [
                    "/api/v1/bf1/players/search",
                    "/api/v1/bf1/players/123",
                    "/api/v1/bf1/players/search",
                    "/api/v1/bf1/players/456",
                ],
            )

    async def test_historical_name_with_different_current_name_is_not_renewed_as_alias(self):
        new, old, pid = CASES[1]
        service = self.service(battlefield_bf_manager_identity_cache_ttl=600)
        for view in ("weapons", "vehicles"):
            found = await service.query_for(None, view, old)
            self.assertEqual((found.player_name, found.persona_id), (new, pid))
        self.assertEqual(len(self.requests), 6)
        self.assertFalse(service._shadow_names)

    async def test_backup_requires_exact_name_and_does_not_requery(self):
        pid = CASES[0][2]
        service = self.service(
            gt=lambda _: httpx.Response(
                200,
                json=self.stats | {"id": pid, "userName": "DifferentPlayer"},
            )
        )
        with self.assertRaises(GameToolsError) as error:
            await service.get_stats("MissingPlayer")
        self.assertIs(error.exception.reason, Failure.NAME_UNVERIFIED)
        self.assertEqual(
            self.paths(), [("BFM", "/api/v1/bf1/players/search"), ("GT", "/bf1/stats/")]
        )

    async def test_concurrent_specialties_share_identity_and_true_platform_scope(self):
        name, _, pid = CASES[0]
        started = asyncio.Event()
        release = asyncio.Event()

        async def handler(request):
            if request.url.path.endswith("/search"):
                started.set()
                await release.wait()
            return self.bf_reply(request)

        service = self.service(bf=handler, battlefield_bf_manager_cache_ttl=0)
        weapons = asyncio.create_task(service.query_for(None, "weapons", name))
        await asyncio.wait_for(started.wait(), 2)
        vehicles = asyncio.create_task(service.query_for(None, "vehicles", name))
        stats = asyncio.create_task(service.get_stats(name.lower()))
        async with asyncio.timeout(2):
            while max(row.waiters for row in service._identity_flights.values()) != 3:
                await asyncio.sleep(0)
        weapons.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await weapons
        release.set()
        results = await asyncio.gather(vehicles, stats)
        self.assertEqual([result.persona_id for result in results], [pid, pid])
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(
            self.paths()[:2],
            [("BFM", "/api/v1/bf1/players/search"), ("BFM", f"/api/v1/bf1/players/{pid}")],
        )
        self.assertFalse(service._identity_flights)
        service.platform = "ps4"
        self.assertEqual((await service.get_stats(pid)).platform, "ps4")
        self.assertEqual(self.paths()[-1], ("GT", "/bf1/stats/"))

    async def test_identity_and_stat_http_share_eight_slots_and_close(self):
        full = asyncio.Event()
        active = 0

        async def block(request):
            nonlocal active
            active += 1
            if active == MAX_IN_FLIGHT:
                full.set()
            try:
                await asyncio.Future()
            finally:
                active -= 1

        service = self.service(bf=block)
        queries = [
            asyncio.create_task(service.get_stats(player))
            for player in ("TestName0", "TestName1", "TestName2", "TestName3", 1, 2, 3, 4)
        ]
        await asyncio.wait_for(full.wait(), 2)
        for ninth in ("OverLimit", 5):
            with self.assertRaises(GameToolsError) as error:
                await service.get_stats(ninth)
            self.assertIs(error.exception.reason, Failure.BUSY)
        self.assertEqual(active, MAX_IN_FLIGHT)
        self.assertEqual(len(service._identity_flights), 4)
        await service.aclose()
        cancelled = await asyncio.gather(*queries, return_exceptions=True)
        self.assertTrue(all(isinstance(outcome, asyncio.CancelledError) for outcome in cancelled))
        self.assertEqual(active, 0)
        self.assertFalse(service._identity_flights or service._in_flight)

    async def test_verified_binding_is_opt_in_write_once_and_reused_on_restart(self):
        name, _, pid = CASES[0]
        bindings = await self.verified_bindings()
        await bindings.bind(USER, name)
        self.assertEqual(self.requests, [])
        options = {
            "battlefield_bf_manager_persist_bindings": True,
            "battlefield_bf_manager_cache_ttl": 0,
            "battlefield_bf_manager_profile_cache_ttl": 30,
        }
        service = self.service(bindings=bindings, **options)
        await service.stats_for(USER, name)
        self.assertIsNone((await bindings.lookup_verified(USER)).verified)
        self.requests.clear()
        await service.query_for(USER, "weapons")
        self.assertEqual(len(self.requests), 3)
        state = await bindings.lookup_verified(USER)
        self.assertIsNone(state.legacy_pid)
        self.assertEqual((state.verified.persona_id, state.verified.display_name), (pid, name))
        self.assertEqual(
            (state.verified.game, state.verified.platform, state.verified.source),
            ("bf1", "pc", "bf-manager"),
        )
        await service.aclose()
        database = BindingDatabase(bindings.database.path)
        await database.initialize(verified_bindings=True)
        service = self.service(bindings=BindingService(database), **options)
        self.requests.clear()
        result = await service.stats_for(USER)
        self.assertEqual((result.persona_id, result.player_name), (pid, name))
        self.assertEqual(self.paths(), [("BFM", f"/api/v1/bf1/stats/{pid}")])
        self.assertEqual(await bindings.lookup(USER, "pc"), (name, None))

    async def test_binding_storage_respects_no_store_and_rejects_durable_conflict(self):
        name, _, pid = CASES[0]
        bindings = await self.verified_bindings()
        await bindings.bind(USER, name)

        def no_store(request):
            response = self.bf_reply(request)
            if "/players/" in request.url.path:
                response.headers["Cache-Control"] = "no-store"
            return response

        service = self.service(
            bindings=bindings,
            bf=no_store,
            battlefield_bf_manager_persist_bindings=True,
            battlefield_bf_manager_identity_cache_ttl=600,
            battlefield_bf_manager_profile_cache_ttl=1800,
        )
        self.assertEqual((await service.stats_for(USER)).persona_id, pid)
        state = await bindings.lookup_verified(USER)
        self.assertIsNone(state.verified)
        self.assertFalse(service._shadow_names)
        self.assertFalse(service._profiles["bf-manager"])
        await bindings.remember_verified(
            USER, state, VerifiedBinding(pid + 1, name, time() - 90, time() - 30)
        )
        self.requests.clear()
        with self.assertRaises(GameToolsError) as error:
            await service.stats_for(USER)
        self.assertIs(error.exception.reason, Failure.IDENTITY_MISMATCH)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual((await bindings.lookup_verified(USER)).verified.persona_id, pid + 1)

    async def test_renamed_players_route_all_player_views_with_verified_pid(self):
        for current, former, pid in CASES:
            service = self.service()
            self.requests.clear()
            summary = await service.aggregate_for(None, current)
            self.assertEqual(
                (summary.stats.source, summary.stats.player_name), ("bf-manager", current)
            )
            self.assertEqual(summary.weapons.state.value, "available")
            self.assertIsNotNone(player_card(summary))
            for kind in ("stats", "weapons", "vehicles", "classes", "modes"):
                result = await service.query_for(None, kind, current)
                self.assertEqual((result.persona_id, result.source), (pid, "bf-manager"))
            self.assertEqual(self.paths().count(("BFM", "/api/v1/bf1/players/search")), 1)
            self.assertTrue(all(source == "BFM" for source, _ in self.paths()))
            same_pid = await service.query_for(None, "classes", f"#{pid}")
            self.assertEqual(same_pid.entries[0].name, "Scout")
            self.assertEqual(same_pid.entries[0].kills, 0)
            self.assertIsNone(same_pid.entries[0].image_url)
            self.assertEqual((await service.query_for(None, "modes", former)).persona_id, pid)

    async def test_gametools_primary_uses_verified_bf_manager_when_name_index_lags(self):
        current, old, pid = CASES[0]
        data = read_fixture("bf1/all.json") | {"id": pid, "userName": old}
        service = self.service(
            gt=lambda _: httpx.Response(200, json=data),
            battlefield_primary_provider="gametools",
        )
        found = await service.aggregate_for(None, current)
        self.assertEqual((found.stats.player_name, found.stats.persona_id), (current, pid))
        self.assertEqual((found.stats.source, found.stats.used_backup), ("bf-manager", True))
        self.assertEqual(
            self.paths(),
            [
                ("GT", "/bf1/all/"),
                ("BFM", "/api/v1/bf1/players/search"),
                ("BFM", f"/api/v1/bf1/players/{pid}"),
                ("BFM", f"/api/v1/bf1/stats/{pid}"),
                ("GT", "/bf1/weapons/"),
                ("GT", "/bf1/vehicles/"),
            ],
        )

    async def test_career_fallback_reuses_identity_on_stale_index_and_skips_optional_images(self):
        current, _, pid = CASES[0]

        def omitted(request):
            if "/players/" in request.url.path:
                return self.bf_reply(request)
            return httpx.Response(200, json={"summary": {"persona_id": pid}})

        service = self.service(bf=omitted)
        result = await service.query_for(None, "classes", current)
        self.assertEqual(
            (result.source, result.persona_id, result.player_name), ("GameTools", pid, current)
        )
        self.assertTrue(result.used_backup)
        self.assertEqual(self.requests[-1][2]["playerid"], str(pid))
        self.assertNotIn("name", self.requests[-1][2])
        self.assertEqual(len(self.requests), 4)

    async def test_primary_server_views_use_matching_endpoints_and_real_zero(self):
        for primary, expected_source, paths in (
            (
                "bf-manager",
                "bf-manager",
                [SERVER_PATH, f"{SERVER_PATH}/12345", "/api/v1/bf1/overview"],
            ),
            ("gametools", "GameTools", ["/bf1/servers/", "/bf1/detailedserver/", "/bf1/status/"]),
        ):
            self.requests.clear()
            service = self.service(battlefield_primary_provider=primary)
            area = ServerSearch("Fixture", region="asia", mode="Conquest", slots="oneToFive")
            listing = await service.query_server(area)
            response = await service.query_server(ServerQuery("12345", view="rotation"))
            status = await service.query_server(StatusQuery())
            self.assertTrue(
                all(result.source == expected_source for result in (listing, response, status))
            )
            self.assertTrue(all(not result.used_backup for result in (listing, response, status)))
            self.assertEqual(status.total.players, 0)
            self.assertEqual([path for _, path in self.paths()], paths)
            if primary == "bf-manager":
                self.assertEqual(self.requests[0][2]["regions"], "Asia")
                self.assertEqual(self.requests[0][2]["slots"], "1-5")
                self.assertEqual(self.requests[0][2]["modes"], "Conquest")
                self.assertEqual(listing.servers[0].players, 0)
                self.assertIsNone(listing.servers[0].map_image_url)
                self.assertEqual(response.rotation[0].map_name, "亞眠")
                self.assertIn("bf-manager", format_server_result(listing, area))

    async def test_server_empty_no_fallback_and_unsupported_region_uses_backup(self):
        service = self.service(bf=lambda _: httpx.Response(200, json={"items": []}))
        result = await service.query_server(ServerSearch("Fixture"))
        self.assertEqual((result.servers, result.used_backup), ((), False))
        result = await service.query_server(ServerSearch("Fixture", region="au"))
        self.assertTrue(result.used_backup)
        self.assertEqual(self.paths(), [("BFM", SERVER_PATH), ("GT", "/bf1/servers/")])

    async def test_both_servers_fail_and_api_error_is_distinct_from_missing_target(self):
        service = self.service(
            bf=lambda _: httpx.Response(200, json={"error": "synthetic source error"}),
            gt=lambda _: httpx.Response(503),
        )
        with self.assertRaises(GameToolsError) as error:
            await service.query_server(StatusQuery())
        self.assertIs(error.exception.cause, FailureCause.API)
        self.assertEqual(self.paths(), [("BFM", "/api/v1/bf1/overview"), ("GT", "/bf1/status/")])
        self.requests.clear()
        service = self.service(bf=lambda _: httpx.Response(200, json={"summary": SERVER_SUMMARY}))
        detail = await service.query_server(ServerQuery("12345", view="rotation"))
        self.assertEqual((detail.rotation, detail.used_backup), ((), True))
        self.assertEqual(len(self.requests), 2)

    async def test_server_failover_is_coalesced_and_recovery_prefers_primary(self):
        started = asyncio.Event()
        release = asyncio.Event()
        fail = True

        def primary(request):
            return httpx.Response(503) if fail else self.bf_reply(request)

        async def backup(request):
            started.set()
            await release.wait()
            return self.gt_reply(request)

        service = self.service(bf=primary, gt=backup)
        query = ServerSearch("Fixture")
        task = asyncio.create_task(service.query_server(query))
        await asyncio.wait_for(started.wait(), 2)
        late = asyncio.create_task(service.query_server(query))
        await asyncio.sleep(0)
        release.set()
        self.assertTrue(all(result.used_backup for result in await asyncio.gather(task, late)))
        self.assertEqual(self.paths(), [("BFM", SERVER_PATH), ("GT", "/bf1/servers/")])
        fail = False
        self.assertEqual((await service.query_server(query)).source, "bf-manager")
        self.assertEqual(self.paths()[-1], ("BFM", SERVER_PATH))

    async def test_structured_traces_have_source_view_reason_pid_and_no_credential(self):
        pid = CASES[0][2]
        records: list[str] = []
        handler = logger.add(lambda entry: records.append(str(entry)), level="DEBUG")
        self.addCleanup(logger.remove, handler)
        service = self.service(
            bf=lambda _: httpx.Response(200, json={"secret": "test-only-secret"})
        )
        result = await service.get_stats(pid)
        self.assertTrue(result.used_backup)
        trace = "\n".join(records)
        self.assertIn("event=upstream_request source=bf-manager", trace)
        self.assertIn("reason=invalid_data cause=invalid_structure fallback=True", trace)
        self.assertIn(f"pid={pid} outcome=ok", trace)
        self.assertIn("event=provider_selected view=stats source=gametools fallback=True", trace)
        self.assertNotIn("test-only-secret", trace)

    async def test_dashboard_concurrent_identity_cache_and_top_three(self):
        gate = asyncio.Event()

        async def respond(req):
            if "/stats/" in req.url.path:
                if len(self.requests) == 5:
                    gate.set()
                await asyncio.wait_for(gate.wait(), 2)
            return self.bf_reply(req)

        service = self.service(bf=respond)
        name, _, pid = CASES[1]
        first, second = await asyncio.gather(
            *(service.aggregate_or_stats_for(None, name) for _ in range(2))
        )
        self.assertEqual(first, second)
        self.assertEqual(first.stats.player_name, name)
        self.assertEqual(
            [r.kills for r in player_card(first).body.vehicles.entries], [729, 698, 452]
        )
        self.assertTrue(all(r.persona_id == pid for r in (first.weapons.data, first.vehicles.data)))
        for kind in ("stats", "weapons", "vehicles"):
            await service.query_for(None, kind, pid)
        await service.aggregate_or_stats_for(None, pid)
        self.assertEqual(len(self.requests), 5)
        self.assertTrue(all(source == "BFM" for source, _ in self.paths()))

    async def test_dashboard_reuses_specialty_and_empty(self):
        self.bfm["vehicles"]["vehicles"] = []
        service = self.service()
        pid = CASES[0][2]
        weapons = await service.query_for(None, "weapons", pid)
        result = await service.aggregate_or_stats_for(None, pid)
        self.assertEqual(result.weapons.data, weapons)
        self.assertEqual(result.vehicles.state.value, "empty")
        self.assertEqual(len(self.requests), 3)

    async def test_dashboard_module_fallback_recovery_and_missing(self):
        pid = CASES[1][2]
        failed = True

        def bf(req):
            if failed and req.url.path.endswith("/weapons"):
                return httpx.Response(503)
            return self.bf_reply(req)

        service = self.service(bf=bf)
        result = await service.aggregate_or_stats_for(None, pid)
        self.assertTrue(result.weapons.data.used_backup)
        self.assertIn("武器 GameTools", player_card(result).identity.source)
        self.assertIn("载具 bf-manager", player_card(result).identity.source)
        self.assertEqual(len(self.requests), 4)
        failed = False
        self.assertEqual(
            (await service.aggregate_or_stats_for(None, pid)).weapons.data.source, "bf-manager"
        )
        self.assertEqual(len(self.requests), 5)
        failed = True
        service = self.service(bf=bf, gt=lambda _: httpx.Response(503))
        result = await service.aggregate_or_stats_for(None, pid)
        self.assertTrue(result.career_available)
        self.assertIsNone(result.weapons.data)
        self.assertTrue(result.vehicles.data.entries)

    async def test_dashboard_gametools_complete_one_call(self):
        service = self.service(battlefield_primary_provider="gametools")
        result = await service.aggregate_or_stats_for(None, CASES[0][2])
        self.assertTrue(result.weapons.data.entries)
        self.assertEqual(self.paths(), [("GT", "/bf1/all/")])

    async def test_dashboard_weapon_counts_are_optional(self):
        self.bfm["weapons"]["weapons"] = [
            {"name": "A", "kills": 2, "hits": 0},
            {"name": "B", "kills": 2},
            {"name": "C", "kills": 0, "hits": 4},
            {"name": "D", "kills": 2, "hits": 7, "shots": 5},
        ]
        report = await self.service().aggregate_or_stats_for(None, CASES[1][2])
        rows = report.weapons.data.entries
        self.assertEqual([r.hits_per_kill for r in rows], [0, None, None, 3.5])
        self.assertEqual(rows[-1].accuracy_percent, 140)

    async def test_dashboard_console_skips_unsupported_primary(self):
        service = self.service(battlefield_default_platform="ps4", battlefield_cache_ttl=0)
        result = await service.aggregate_for(None, CASES[1][2])
        self.assertTrue(result.weapons.data.used_backup)
        self.assertEqual(self.paths(), [("GT", "/bf1/all/")])

    async def test_relative_artwork_is_normalized_without_merging(self):
        for row in self.bfm["weapons"]["weapons"][1:3]:
            row["image"] = "/bf1/weapons/WinchesterBurton-ce3988cc.png"
        rows = (await self.service().query_for(None, "weapons", CASES[1][2])).entries[1:3]
        self.assertEqual(rows[0].image_url, rows[1].image_url)
        self.assertTrue(rows[0].image_url.startswith("https://"))
        self.assertNotEqual(rows[0].source_id, rows[1].source_id)

    async def test_dashboard_no_store_reuses_backup_sections(self):
        def bf(request):
            if request.url.path.endswith("search"):
                return httpx.Response(200, json={"personas": []})
            return httpx.Response(503)

        service = self.service(bf=bf, battlefield_cache_ttl=0)
        result = await service.aggregate_for(None, CASES[1][1])
        self.assertTrue(result.weapons.data.used_backup)
        self.assertTrue(result.vehicles.data.used_backup)
        self.assertEqual([path for source, path in self.paths() if source == "GT"], ["/bf1/all/"])

    async def test_single_source_reuses_warm_equipment(self):
        paths = []

        def handler(req):
            paths.append(req.url.path)
            return self.gt_reply(req)

        cfg = Config()
        service = BF1Service(
            GameToolsClient(cfg, transport=httpx.MockTransport(handler)), None, cfg
        )
        self.addAsyncCleanup(service.aclose)
        pid = CASES[0][2]
        for kind in ("weapons", "vehicles", "stats"):
            await service.query_for(None, kind, pid)
        result = await service.aggregate_or_stats_for(None, pid)
        self.assertTrue(result.vehicles.data.entries)
        self.assertEqual(len(paths), 3)

    async def test_single_source_warm_ranking_survives_failed_career(self):
        def handler(req):
            if req.url.path == "/bf1/stats/":
                return httpx.Response(404)
            return self.gt_reply(req)

        cfg = Config()
        service = BF1Service(
            GameToolsClient(cfg, transport=httpx.MockTransport(handler)), None, cfg
        )
        self.addAsyncCleanup(service.aclose)
        pid = CASES[0][2]
        await service.query_for(None, "weapons", pid)
        result = await service.aggregate_or_stats_for(None, pid)
        self.assertFalse(result.career_available)
        self.assertTrue(result.weapons.data.entries)
        self.assertTrue(result.vehicles.data.entries)

    async def test_last_waiter_stops_http_and_new_request_recovers(self):
        entered, stopped = asyncio.Event(), asyncio.Event()

        async def respond(req):
            if entered.is_set():
                return self.bf_reply(req)
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        service = self.service(bf=respond)
        pid = CASES[0][2]
        query = asyncio.create_task(service.get_stats(pid))
        await asyncio.wait_for(entered.wait(), 2)
        query.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await query
        await asyncio.wait_for(stopped.wait(), 2)
        self.assertEqual((await service.get_stats(pid)).persona_id, pid)
        self.assertFalse(service._fetch_waiters)
        self.assertEqual(len(self.requests), 2)

    async def test_twenty_users_share_dashboard_then_specialties(self):
        service = self.service()
        name, _, pid = CASES[1]
        answers = await asyncio.gather(
            *(service.aggregate_for(("OneBot V11", str(i)), name) for i in range(20))
        )
        self.assertTrue(all(row.stats.persona_id == pid for row in answers))
        for kind in ("weapons", "vehicles"):
            await service.query_for(None, kind, name, reuse_aggregate=True)
        self.assertEqual(len(self.requests), 5)
        self.assertTrue(all(source == "BFM" for source, _ in self.paths()))

    async def test_dashboard_identity_conflict_releases_sibling_requests(self):
        pid = CASES[0][2]
        started = asyncio.Event()

        async def respond(req):
            if req.url.path.endswith("/weapons"):
                await started.wait()
                return httpx.Response(200, json={"persona_id": pid + 1, "weapons": []})
            if req.url.path.endswith("/vehicles"):
                started.set()
                await asyncio.Event().wait()
            return self.bf_reply(req)

        service = self.service(bf=respond)
        with self.assertRaises(GameToolsError) as caught:
            await asyncio.wait_for(service.aggregate_for(None, pid), 2)
        self.assertEqual(caught.exception.reason, Failure.IDENTITY_MISMATCH)
        await asyncio.sleep(0)
        self.assertFalse(service._in_flight or service._routing or service._fetch_waiters)
        self.assertTrue(all(source == "BFM" for source, _ in self.paths()))
