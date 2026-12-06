import asyncio
import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from nonebot_plugin_battlefield.bf1 import (
    CACHE_SIZE,
    MAX_IN_FLIGHT,
    BF1Service,
    BF1Stats,
    InvalidPersonaID,
    NoBinding,
    parse_stats,
)
from nonebot_plugin_battlefield.bf1_aggregate import SectionState, parse_aggregate
from nonebot_plugin_battlefield.bf1_details import equipment_matches, parse_details
from nonebot_plugin_battlefield.bf1_servers import ServerSearch, StatusQuery
from nonebot_plugin_battlefield.bf1_values import MAX_INT64, asset_url, stat_count
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.gametools import Failure, GameToolsClient, GameToolsError

FIXTURES = Path(__file__).with_name("fixtures") / "bf1"
PAYLOADS = {path.stem: json.loads(path.read_bytes()) for path in FIXTURES.glob("*.json")}
PLAYER = "AuditPlayer"
PERSONA = 9000000000001
USER = ("OneBot V11", "10001")
MINIMAL_STATS = {"userName": PLAYER, "id": PERSONA, "kills": 0}
STATUS = {"regions": {"ALL": {"amounts": {"soldierAmount": 0}}}}
SAMPLE_TIME = datetime(2026, 12, 6, tzinfo=UTC)


class BF1DataTests(unittest.TestCase):
    def test_real_base_stats_cover_all_adopted_fields(self) -> None:
        stats = parse_stats(PAYLOADS["stats"], platform="pc", queried_at=SAMPLE_TIME)
        self.assertEqual(stats.player_name, PLAYER)
        self.assertEqual(
            (stats.persona_id, stats.user_id, stats.platform), (PERSONA, PERSONA + 1, "pc")
        )
        self.assertTrue(stats.avatar_url.startswith("https://eaavatarservice."))
        self.assertTrue(stats.rank_image_url.startswith("https://eaassets-"))
        self.assertEqual(
            (stats.rank, stats.rank_name, stats.seconds_played), (79, "Rank 79", 300848)
        )
        self.assertEqual((stats.rank_progress, stats.rank_progress_target), (16170, 250000))
        self.assertAlmostEqual(stats.rank_progress_percent, 6.468)
        self.assertEqual(
            (stats.kills, stats.deaths, stats.kd, stats.kpm, stats.spm),
            (3282, 4628, 0.71, 0.65, 1052.25),
        )
        self.assertEqual(
            (stats.win_percent, stats.accuracy_percent, stats.headshot_percent),
            (51.84, 11.13, 7.53),
        )
        self.assertEqual((stats.rounds_played, stats.wins, stats.losses), (245, 127, 118))
        self.assertAlmostEqual(stats.kills_per_round, 3282 / 245)
        self.assertEqual(
            (
                stats.skill,
                stats.infantry_kill_death_ratio,
                stats.infantry_kills_per_minute,
                stats.best_class,
            ),
            (224.74, 0.62, 0.57, "Assault"),
        )
        self.assertEqual(
            (
                stats.headshot_kills,
                stats.longest_headshot_m,
                stats.highest_kill_streak,
                stats.dogtags_taken,
            ),
            (247, 182.68, 21, 79),
        )
        self.assertEqual(
            (stats.heals, stats.revives, stats.repairs, stats.kill_assists), (3922, 1024, 239, 159)
        )
        self.assertEqual((stats.avenger_kills, stats.savior_kills), (390, 403))
        self.assertEqual(
            (stats.award_score, stats.bonus_score, stats.squad_score), (1507000, 1343890, 482340)
        )
        self.assertIsInstance(stats.heals, int)
        self.assertIs(stats.queried_at, SAMPLE_TIME)
        self.assertEqual(stats.source, "GameTools")

    def test_real_aggregate_and_independent_models_agree(self) -> None:
        data = parse_aggregate(PAYLOADS["all"], platform="pc")
        self.assertEqual(data.stats, parse_stats(PAYLOADS["stats"], platform="pc"))
        for kind, route, length in (
            ("weapons", "weapons", 246),
            ("vehicles", "vehicles", 44),
            ("classes", "classes", 7),
            ("modes", "gamemode", 8),
        ):
            with self.subTest(kind=kind):
                section = data.section(kind)
                self.assertIs(section.state, SectionState.AVAILABLE)
                self.assertEqual(len(section.data.entries), length)
                solo = parse_details(kind, PAYLOADS[route], platform="pc")
                entries = section.data.entries
                if kind == "classes":
                    assault = next(entry for entry in entries if entry.name == "Assault")
                    self.assertAlmostEqual(assault.spm, 988134 * 60 / 120911)
                    self.assertAlmostEqual(assault.career_time_percent, 12091100 / 300848)
                    self.assertTrue(assault.alt_image_url.startswith("https://cdn.gametools."))
                    self.assertTrue(assault.image_url.startswith("https://cdn.gametools."))
                    self.assertTrue({"Pilot", "Tanker", "Cavalry"} <= {e.name for e in entries})
                    entries = tuple(replace(entry, career_time_percent=None) for entry in entries)
                self.assertEqual(solo.entries, entries)
        (weapon,) = equipment_matches(data.weapons.data.entries, "Automatico M1918 Trench")
        self.assertEqual(
            (weapon.shots_fired, weapon.shots_hit, weapon.headshot_kills), (23651, 2994, 49)
        )
        self.assertEqual((weapon.headshot_percent, weapon.hits_per_kill), (9.78, 5.98))
        self.assertTrue(weapon.image_url.startswith("https://eaassets-"))
        (vehicle,) = equipment_matches(data.vehicles.data.entries, "A7v heavy tank")
        self.assertEqual((vehicle.destroyed, vehicle.seconds_played), (1, 1165))
        self.assertTrue(vehicle.image_url.startswith("https://eaassets-"))
        operations, shock_operations, *_ = data.modes.data.entries
        self.assertEqual((operations.decided_rounds, shock_operations.decided_rounds), (164, 164))
        self.assertEqual(data.stats.rounds_played, 245)
        self.assertFalse(hasattr(data.stats, "total_vehicles_destroyed"))
        self.assertFalse(hasattr(data, "sessions"))

    def test_missing_invalid_empty_partial_and_zero_sections(self) -> None:
        data = parse_aggregate(
            MINIMAL_STATS
            | {
                "vehicles": None,
                "classes": [],
                "gamemodes": [
                    {"gamemodeName": "Operations", "wins": 0.0, "losses": 0.0, "winPercent": "0%"},
                    False,
                ],
            }
        )
        self.assertEqual(data.stats.kills, 0)
        self.assertIs(data.weapons.state, SectionState.MISSING)
        self.assertIs(data.vehicles.state, SectionState.INVALID)
        self.assertIs(data.classes.state, SectionState.EMPTY)
        self.assertEqual(data.classes.data.entries, ())
        self.assertIs(data.modes.state, SectionState.PARTIAL)
        self.assertEqual(data.modes.data.skipped_rows, 1)
        (mode,) = data.modes.data.entries
        self.assertEqual((mode.wins, mode.losses, mode.decided_rounds), (0, 0, 0))
        self.assertIsNone(mode.win_percent)
        for invalid in (
            {"weapons": []},
            {"kills": 0},
            {"userName": PLAYER, "id": PERSONA},
            {"userName": PLAYER, "bestClass": "Assault", "totalRankProgress": 0},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(GameToolsError) as caught:
                parse_aggregate(invalid)
            self.assertIs(caught.exception.reason, Failure.INVALID_DATA)

    def test_numeric_ranges_zero_denominators_and_case_sensitive_fields(self) -> None:
        for invalid in (
            True,
            "1",
            -1,
            1.5,
            float("nan"),
            float("inf"),
            MAX_INT64 + 1,
            float(1 << 63),
        ):
            with self.subTest(invalid=invalid):
                self.assertIsNone(stat_count(invalid))
        self.assertEqual(stat_count(0.0), 0)
        self.assertEqual(stat_count(320.0), 320)
        self.assertEqual(stat_count(MAX_INT64), MAX_INT64)
        stats = parse_stats(
            {
                "id": float(PERSONA),
                "userId": 0,
                "kills": 0.0,
                "deaths": 0.0,
                "secondsPlayed": 0.0,
                "headShots": 0.0,
                "headshots": "0%",
                "accuracy": "0.25%",
                "roundsPlayed": 0,
                "wins": 0,
                "loses": 0,
                "losses": 100,
                "heals": 0.5,
                "currentRankProgress": 0,
                "totalRankProgress": 0,
            }
        )
        self.assertEqual((stats.seconds_played, stats.headshot_kills, stats.losses), (0, 0, 0))
        self.assertEqual(stats.accuracy_percent, 0.25)
        for name in (
            "persona_id",
            "user_id",
            "kd",
            "kpm",
            "win_percent",
            "headshot_percent",
            "kills_per_round",
            "heals",
            "rank_progress_percent",
        ):
            self.assertIsNone(getattr(stats, name), name)
        base = {"kills": 10, "deaths": 2, "roundsPlayed": 5, "headShots": 1, "wins": 1, "loses": 3}
        derived = parse_stats(base)
        self.assertEqual(
            (
                derived.headshot_kills,
                derived.headshot_percent,
                derived.kd,
                derived.kills_per_round,
                derived.win_percent,
            ),
            (1, 10, 5, 2, 25),
        )
        invalid = parse_stats(base | {"headshots": 101, "winPercent": True, "killDeath": "3"})
        self.assertIsNone(invalid.headshot_percent)
        self.assertIsNone(invalid.win_percent)
        self.assertIsNone(invalid.kd)
        (mode,) = parse_details(
            "modes", {"gamemodes": [{"gamemodeName": "Incomplete", "wins": 0.0, "losses": None}]}
        ).entries
        self.assertIsNone(mode.decided_rounds)
        self.assertIsNone(mode.win_percent)
        (soldier,) = parse_details(
            "classes",
            {"classes": [{"className": "Scout", "secondsPlayed": 1, "score": 0}]},
            career_seconds=0,
        ).entries
        self.assertEqual(soldier.spm, 0)
        self.assertIsNone(soldier.career_time_percent)

    def test_weapon_efficiency_and_asset_url_validation(self) -> None:
        row = {
            "weaponName": "Example",
            "kills": 3.0,
            "shotsHit": 1.0,
            "shotsFired": 10,
            "headshotKills": 0,
            "headshots": "0%",
            "image": "https://cdn.example.test/a.png",
        }
        entries = parse_details(
            "weapons",
            {
                "weapons": [
                    row | {"hitVKills": 0.33},
                    row,
                    row | {"hitVKills": 3},
                    row | {"hitVKills": False},
                    row | {"kills": 0, "hitVKills": 0, "shotsFired": 0},
                ]
            },
        ).entries
        self.assertEqual(
            [entry.hits_per_kill for entry in entries], [0.33, 1 / 3, None, None, None]
        )
        self.assertEqual(entries[0].headshot_percent, 0)
        self.assertEqual(entries[0].image_url, row["image"])
        self.assertEqual(entries[0].shots_hit, 1)
        self.assertIsNone(entries[-1].accuracy_percent)
        self.assertIsNone(entries[-1].headshot_percent)
        for value in (
            "file:///a",
            "//cdn.example/a",
            "https://user:secret@cdn.example/a",
            "https://cdn.example:bad/a",
            "https://cdn.example/a b",
            "https://cdn.example/" + "a" * 2048,
        ):
            self.assertIsNone(asset_url(value))


class AggregateServiceTests(unittest.IsolatedAsyncioTestCase):
    def service(self, respond=None, **options) -> BF1Service:
        self.requests = []
        self.bindings = AsyncMock()

        async def record(request):
            self.requests.append((request.url.path, dict(request.url.params)))
            if respond is not None:
                return await respond(request)
            return httpx.Response(200, json=PAYLOADS[request.url.path.split("/")[-2]])

        config = Config(**options)
        client = GameToolsClient(config, transport=httpx.MockTransport(record))
        service = BF1Service(client, self.bindings, config)
        self.addAsyncCleanup(service.aclose)
        return service

    async def test_bound_name_and_verified_persona_share_cached_projection(self) -> None:
        service = self.service(
            battlefield_default_platform="ps4", battlefield_default_language="en-us"
        )
        self.bindings.lookup.return_value = None
        with self.assertRaises(NoBinding):
            await service.aggregate_for(USER)
        with self.assertRaises(InvalidPersonaID):
            await service.aggregate_for(None, "#0")
        self.assertEqual(self.requests, [])
        self.bindings.lookup.return_value = (PLAYER, None)
        name = await service.aggregate_for(USER)
        persona = await service.aggregate_for(None, f"#{PERSONA}")
        self.assertIs(name, persona)
        self.bindings.remember.assert_awaited_once_with(USER, PLAYER, "ps4", PERSONA)
        common = {"platform": "ps4", "lang": "en-us", "format_values": "false"}
        self.assertEqual(
            self.requests,
            [
                ("/bf1/all/", common | {"name": PLAYER}),
            ],
        )
        self.assertEqual(persona.stats.platform, "ps4")
        self.assertEqual(persona.stats.queried_at.tzinfo, UTC)
        with self.assertRaises(GameToolsError) as caught:
            await service.aggregate_for(None, PERSONA + 5)
        self.assertIs(caught.exception.reason, Failure.IDENTITY_MISMATCH)
        self.assertIs(await service.aggregate_for(None, PLAYER), name)

    async def test_cache_projection_is_opt_in_and_keeps_timestamp_and_one_entry(self) -> None:
        service = self.service()
        aggregate = await service.aggregate_for(None, PLAYER)
        self.assertIs(await service.aggregate_for(None, PLAYER), aggregate)
        classes = await service.query_for(None, "classes", PLAYER, reuse_aggregate=True)
        self.assertIs(classes, aggregate.classes.data)
        self.assertIs(classes.queried_at, aggregate.stats.queried_at)
        self.assertIs(
            await service.query_for(None, "stats", PLAYER, reuse_aggregate=True), aggregate.stats
        )
        self.assertEqual(len(service._cache), 1)
        self.assertEqual(len(self.requests), 1)

        independent = await service.query_for(None, "classes", PLAYER)
        self.assertIsNot(independent, classes)
        self.assertTrue(all(entry.career_time_percent is None for entry in independent.entries))
        self.assertIs(
            await service.query_for(None, "classes", PLAYER, reuse_aggregate=True), independent
        )
        self.assertEqual(self.requests[-1][0], "/bf1/classes/")
        self.assertNotIn("format_values", self.requests[-1][1])
        standalone_stats = await service.get_stats(PLAYER)
        self.assertIsNot(standalone_stats, aggregate.stats)
        self.assertEqual(self.requests[-1][0], "/bf1/stats/")
        self.assertIs(await service.aggregate_for(None, PLAYER), aggregate)

    async def test_projection_observes_ttl_platform_and_language_for_same_persona(self) -> None:
        service = self.service(battlefield_cache_ttl=5)
        with patch("nonebot_plugin_battlefield.bf1.monotonic", return_value=10) as clock:
            aggregate = await service.aggregate_for(None, PLAYER)
            clock.return_value = 14
            self.assertIs(
                await service.query_for(None, "weapons", PLAYER, reuse_aggregate=True),
                aggregate.weapons.data,
            )
            self.assertIs(
                await service.query_for(None, "weapons", PERSONA, reuse_aggregate=True),
                aggregate.weapons.data,
            )
            service.platform = "xboxone"
            self.assertIsNot(
                await service.query_for(None, "vehicles", PLAYER, reuse_aggregate=True),
                aggregate.vehicles.data,
            )
            service.platform = "pc"
            service.language = "en-us"
            self.assertIsNot(
                await service.query_for(None, "modes", PLAYER, reuse_aggregate=True),
                aggregate.modes.data,
            )
            service.language = "zh-cn"
            clock.return_value = 15
            self.assertIsNot(
                await service.query_for(None, "weapons", PLAYER, reuse_aggregate=True),
                aggregate.weapons.data,
            )
        self.assertEqual(
            [path for path, _ in self.requests],
            [
                "/bf1/all/",
                "/bf1/vehicles/",
                "/bf1/gamemode/",
                "/bf1/weapons/",
            ],
        )

    async def test_empty_segments_reused_and_degraded_segments_never_reused(self) -> None:
        async def respond(request):
            kind = request.url.path.split("/")[-2]
            if kind == "all":
                return httpx.Response(
                    200,
                    json=MINIMAL_STATS
                    | {
                        "weapons": None,
                        "classes": [],
                        "gamemodes": [
                            PAYLOADS["gamemode"]["gamemodes"][0],
                            False,
                        ],
                    },
                )
            return httpx.Response(200, json=PAYLOADS[kind])

        service = self.service(respond)
        independent = await service.query_for(None, "weapons", PLAYER)
        aggregate = await service.aggregate_for(None, PLAYER)
        self.assertIs(
            await service.query_for(None, "weapons", PLAYER, reuse_aggregate=True), independent
        )
        self.assertIs(
            await service.query_for(None, "classes", PLAYER, reuse_aggregate=True),
            aggregate.classes.data,
        )
        self.assertIsNot(
            await service.query_for(None, "modes", PLAYER, reuse_aggregate=True),
            aggregate.modes.data,
        )
        await service.query_for(None, "vehicles", PLAYER, reuse_aggregate=True)
        self.assertEqual(
            [url for url, _ in self.requests],
            [
                "/bf1/weapons/",
                "/bf1/all/",
                "/bf1/gamemode/",
                "/bf1/vehicles/",
            ],
        )

    async def test_newer_direct_query_wins_even_after_its_entry_is_evicted(self) -> None:
        async def respond(request):
            kind = request.url.path.split("/")[-2]
            return httpx.Response(200, json=STATUS if kind == "status" else PAYLOADS[kind])

        service = self.service(respond)
        with patch("nonebot_plugin_battlefield.bf1.CACHE_SIZE", 2):
            aggregate = await service.aggregate_for(None, PLAYER)
            direct = await service.query_for(None, "weapons", PLAYER)
            self.assertIs(
                await service.query_for(None, "weapons", PLAYER, reuse_aggregate=True), direct
            )
            await service.aggregate_for(
                None, PLAYER
            )  # Keep aggregate hot while evicting direct data.
            await service.query_server(StatusQuery())
            latest = await service.query_for(None, "weapons", PLAYER, reuse_aggregate=True)
            self.assertIsNot(latest, aggregate.weapons.data)
            self.assertIsNot(latest, direct)
        self.assertEqual(
            [url for url, _ in self.requests],
            [
                "/bf1/all/",
                "/bf1/weapons/",
                "/bf1/status/",
                "/bf1/weapons/",
            ],
        )

    async def test_aggregate_finishing_after_direct_does_not_replace_it(self) -> None:
        started, release = asyncio.Event(), asyncio.Event()

        async def respond(request):
            if request.url.path == "/bf1/all/":
                started.set()
                await release.wait()
                return httpx.Response(200, json=PAYLOADS["all"])
            return httpx.Response(200, json={"userName": PLAYER, "id": PERSONA, "weapons": []})

        service = self.service(respond)
        pending = asyncio.create_task(service.aggregate_for(None, PLAYER))
        await asyncio.wait_for(started.wait(), timeout=2)
        direct = await service.query_for(None, "weapons", PLAYER)
        release.set()
        aggregate = await pending
        self.assertTrue(aggregate.weapons.data.entries)
        self.assertEqual(direct.entries, ())
        self.assertIs(
            await service.query_for(None, "weapons", PLAYER, reuse_aggregate=True), direct
        )

    async def test_shared_successful_cache_is_bounded_at_256(self) -> None:
        async def respond(request):
            if request.url.path == "/bf1/all/":
                return httpx.Response(200, json=MINIMAL_STATS)
            if request.url.path == "/bf1/status/":
                return httpx.Response(200, json=STATUS)
            name = request.url.params["name"]
            return httpx.Response(200, json={"rank": 42, "userName": name, "id": 1 + int(name[4:])})

        service = self.service(respond)
        aggregate = await service.aggregate_for(None, PLAYER)
        status = await service.query_server(StatusQuery())
        for index in range(CACHE_SIZE - 1):
            await service.get_stats(f"Test{index}")
        self.assertEqual(len(service._cache), CACHE_SIZE)
        self.assertEqual(len(service._names), CACHE_SIZE)
        self.assertIs(await service.query_server(StatusQuery()), status)
        self.assertIsNot(await service.aggregate_for(None, PLAYER), aggregate)
        self.assertEqual(sum(path == "/bf1/all/" for path, _ in self.requests), 2)

    async def test_singleflight_mixed_concurrency_and_shutdown(self) -> None:
        all_started = asyncio.Event()

        async def respond(_request):
            if len(self.requests) == MAX_IN_FLIGHT:
                all_started.set()
            await asyncio.Event().wait()

        service = self.service(respond)
        controller = asyncio.create_task(service.aggregate_or_stats_for(None, PLAYER))
        tasks = [controller]
        tasks.extend(
            asyncio.create_task(service.get_stats(f"Test{i}")) for i in range(MAX_IN_FLIGHT - 2)
        )
        tasks.append(asyncio.create_task(service.query_server(ServerSearch("Test server"))))
        try:
            await asyncio.wait_for(all_started.wait(), timeout=2)
            follower = asyncio.create_task(service.aggregate_for(None, PLAYER))
            tasks.append(follower)
            await asyncio.sleep(0)
            controller.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await controller
            self.assertFalse(follower.done())
            with self.assertRaises(GameToolsError) as caught:
                await service.aggregate_or_stats_for(None, "NoRoom")
            self.assertIs(caught.exception.reason, Failure.BUSY)
        finally:
            await service.aclose()
            results = await asyncio.gather(*tasks, return_exceptions=True)
        self.assertTrue(all(isinstance(result, asyncio.CancelledError) for result in results))
        self.assertEqual(len(self.requests), MAX_IN_FLIGHT)
        self.assertEqual(len(service._cache), 0)
        self.assertTrue(service.client.http.is_closed)
        with self.assertRaises(GameToolsError) as caught:
            await service.aggregate_or_stats_for(None, PLAYER)
        self.assertIs(caught.exception.reason, Failure.API_UNAVAILABLE)
        self.assertEqual(len(self.requests), MAX_IN_FLIGHT)

    async def test_invalid_aggregate_falls_back_once_and_uses_existing_stats_path(self) -> None:
        async def respond(request):
            if request.url.path == "/bf1/all/":
                return httpx.Response(200, json={"userName": PLAYER, "id": PERSONA, "weapons": []})
            return httpx.Response(200, json=PAYLOADS["stats"])

        service = self.service(respond)
        self.bindings.lookup.return_value = (PLAYER, None)
        first = await service.aggregate_or_stats_for(USER)
        self.assertIsInstance(first, BF1Stats)
        self.assertEqual(self.bindings.lookup.await_count, 1)
        self.assertEqual([path for path, _ in self.requests], ["/bf1/all/", "/bf1/stats/"])
        self.assertIs(await service.aggregate_or_stats_for(None, PLAYER), first)
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.requests[-1][0], "/bf1/all/")

    async def test_429_blocks_fallback_and_other_uncached_queries(self) -> None:
        async def respond(request):
            if request.url.path == "/bf1/stats/":
                return httpx.Response(200, json=PAYLOADS["stats"])
            return httpx.Response(429, headers={"Retry-After": "10"})

        service = self.service(respond)
        await service.get_stats(PLAYER)
        for call in (service.aggregate_or_stats_for, service.aggregate_for):
            with self.assertRaises(GameToolsError) as caught:
                await call(None, PLAYER)
            self.assertIs(caught.exception.reason, Failure.RATE_LIMITED)
        self.assertEqual(len(self.requests), 2)
        with self.assertRaises(GameToolsError) as caught:
            await service.query_for(None, "vehicles", PLAYER)
        self.assertIs(caught.exception.reason, Failure.RATE_LIMITED)
        self.assertEqual(len(self.requests), 2)

    async def test_transport_failure_only_uses_a_fresh_cached_basic_result(self) -> None:
        async def respond(request):
            if request.url.path == "/bf1/all/":
                return httpx.Response(503)
            return httpx.Response(200, json=PAYLOADS["stats"])

        service = self.service(respond, battlefield_cache_ttl=2)
        with patch("nonebot_plugin_battlefield.bf1.monotonic", return_value=5) as clock:
            cached = await service.get_stats(PLAYER)
            self.assertIs(await service.aggregate_or_stats_for(None, PLAYER), cached)
            clock.return_value = 7
            with self.assertRaises(GameToolsError) as caught:
                await service.aggregate_or_stats_for(None, PLAYER)
            self.assertIs(caught.exception.reason, Failure.API_UNAVAILABLE)
        self.assertEqual([path for path, _ in self.requests], ["/bf1/stats/"] + ["/bf1/all/"] * 4)
