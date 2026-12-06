import asyncio
import unittest
from unittest.mock import AsyncMock

import httpx

from nonebot_plugin_battlefield.bf1 import MAX_IN_FLIGHT, BF1Service, InvalidPersonaID, parse_player
from nonebot_plugin_battlefield.bf1_details import (
    MAX_DETAIL_ROWS,
    ClassStats,
    ModeStats,
    VehicleStats,
    WeaponStats,
    parse_details,
    rank_equipment,
)
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.formatting import MAX_DETAIL_MESSAGE, format_details
from nonebot_plugin_battlefield.gametools import (
    MAX_RESPONSE_BYTES,
    Failure,
    GameToolsClient,
    GameToolsError,
)

WEAPON = {
    "weaponName": "SMLE MKIII",
    "type": "Bolt action",
    "kills": 80,
    "timeEquipped": 1200,
    "killsPerMinute": 4.2,
    "headshotKills": 12,
    "headshots": 15.0,
    "accuracy": 40.5,
    "shotsHit": 30,
    "shotsFired": 100,
    "hitVKills": 2.5,
}
VEHICLE = {
    "vehicleName": "Heavy Tank",
    "type": "Heavy tank",
    "kills": 20,
    "destroyed": 3,
    "timeIn": 600,
    "killsPerMinute": 2.1,
}
CLASS = {"className": "Scout", "kills": 24, "score": 1234, "timePlayed": "0:02:00.125000"}
MODE = {"gamemodeName": "Operations", "wins": 2, "losses": 1, "winPercent": 66.67, "score": 675}
IDENTITY = {"userName": "ExampleEAID", "id": 794397421}
RESPONSES = {
    "stats": {"rank": 123},
    "weapons": {"weapons": [WEAPON]},
    "vehicles": {"vehicles": [VEHICLE]},
    "classes": {"classes": [CLASS]},
    "gamemode": {"gamemodes": [MODE]},
}


class DetailParserTests(unittest.TestCase):
    def test_maps_all_detail_types(self) -> None:
        for kind, path, expected in (
            (
                "weapons",
                "weapons",
                WeaponStats(
                    "SMLE MKIII",
                    "Bolt action",
                    80,
                    1200,
                    40.5,
                    12,
                    15,
                    4.2,
                    shots_fired=100,
                    shots_hit=30,
                ),
            ),
            ("vehicles", "vehicles", VehicleStats("Heavy Tank", "Heavy tank", 20, 3, 600, 2.1)),
            ("classes", "classes", ClassStats("Scout", 24, 120, 1234, 12, spm=617)),
            ("modes", "gamemode", ModeStats("Operations", 2, 1, 66.67, 675, decided_rounds=3)),
        ):
            with self.subTest(kind=kind):
                parsed = parse_details(kind, RESPONSES[path] | {"userName": "ExampleEAID"})
                self.assertEqual(parsed.player_name, "ExampleEAID")
                self.assertEqual(parsed.entries, (expected,))

    def test_missing_invalid_and_zero_metrics(self) -> None:
        weapon = {
            "weaponName": "Unused",
            "kills": 0,
            "headshotKills": 0,
            "shotsHit": 0,
            "shotsFired": 0,
            "timeEquipped": 0,
            "accuracy": None,
            "killsPerMinute": True,
        }
        result = parse_details(
            "weapons",
            {
                "weapons": [
                    weapon,
                    None,
                    {"weaponName": "Incomplete"},
                    {"weaponName": "No kill count", "timeEquipped": 20, "kills": "0"},
                ]
            },
        )
        self.assertEqual(
            result.entries[0],
            WeaponStats("Unused", None, 0, 0, None, 0, None, None, shots_fired=0, shots_hit=0),
        )
        reply = format_details(result, "pc", limit=5)
        self.assertIn("击杀 0", reply)
        self.assertIn("爆头击杀 0", reply)
        self.assertNotIn("爆头率", reply)
        self.assertNotIn("命中率", reply)
        self.assertNotIn("KPM", reply)
        self.assertNotIn("Incomplete", reply)
        self.assertIn("• No kill count｜时长", reply)
        mode = {"gamemodeName": "Unused", "wins": 0, "losses": 0, "winPercent": None}
        self.assertEqual(parse_details("modes", {"gamemodes": [mode]}).entries[0].win_percent, None)
        mode["winPercent"] = 0.0
        parsed_mode = parse_details("modes", {"gamemodes": [mode]})
        self.assertIsNone(parsed_mode.entries[0].win_percent)
        self.assertIn("胜率 0.00%", format_details(parsed_mode, "pc", limit=5))

    def test_formatted_percent_and_reliable_fallbacks(self) -> None:
        weapons = {
            "weapons": [
                WEAPON | {"accuracy": "0.5%", "headshots": "10%"},
                WEAPON | {"accuracy": None, "headshots": None, "killsPerMinute": None},
                WEAPON
                | {
                    "accuracy": 300,
                    "shotsHit": 200,
                    "shotsFired": 100,
                    "headshotKills": 100,
                    "headshots": None,
                },
            ]
        }
        formatted, computed, impossible = parse_details("weapons", weapons).entries
        self.assertEqual((formatted.accuracy_percent, formatted.headshot_percent), (0.5, 10))
        self.assertEqual(
            (computed.accuracy_percent, computed.headshot_percent, computed.kpm), (30, 15, 4)
        )
        self.assertIsNone(impossible.accuracy_percent)
        self.assertIsNone(impossible.headshot_percent)
        modes = {"gamemodes": [MODE | {"winPercent": None, "score": None}]}
        (entry,) = parse_details("modes", modes).entries
        self.assertAlmostEqual(entry.win_percent, 200 / 3)
        self.assertIsNone(entry.score)
        classes = {"classes": [CLASS | {"secondsPlayed": 0, "kpm": 0.0}]}
        (entry,) = parse_details("classes", classes).entries
        self.assertEqual((entry.seconds_played, entry.kpm), (0, 0))

    def test_empty_data_and_malformed_payloads_are_distinct(self) -> None:
        empty = parse_details("vehicles", {"vehicles": []})
        self.assertEqual(empty.entries, ())
        self.assertIn("暂无载具战绩", format_details(empty, "pc", limit=5))
        for payload in (
            {},
            {"vehicles": None},
            {"vehicles": {}},
            {"vehicles": [False, {"kills": 1}]},
            {"vehicles": [VEHICLE] * (MAX_DETAIL_ROWS + 1)},
        ):
            with (
                self.subTest(field_type=type(payload.get("vehicles"))),
                self.assertRaises(GameToolsError) as caught,
            ):
                parse_details("vehicles", payload)
            self.assertIs(caught.exception.reason, Failure.INVALID_DATA)

    def test_names_sorting_and_exact_matches(self) -> None:
        entries = parse_details(
            "weapons",
            {
                "weapons": [
                    WEAPON | {"weaponName": "zero", "kills": 0},
                    WEAPON | {"type": "One"},
                    WEAPON | {"weaponName": "missing", "kills": None},
                    WEAPON | {"type": "Two"},
                    WEAPON | {"weaponName": "Highest", "kills": 100},
                    WEAPON | {"weaponName": "X" * 101},
                    WEAPON | {"weaponName": "New\nLine"},
                ]
            },
        )
        rankings = rank_equipment(entries.entries)
        self.assertEqual(
            [(rank, entry.name) for rank, entry in rankings],
            [
                (1, "Highest"),
                (2, "SMLE MKIII"),
                (2, "SMLE MKIII"),
                (4, "zero"),
                (None, "missing"),
            ],
        )
        self.assertEqual([entry.category for _, entry in rankings[1:3]], ["One", "Two"])
        ambiguous = format_details(entries, "pc", limit=5, equipment_name=" smle  mkiii ")
        self.assertIn("2 条同名装备", ambiguous)
        self.assertIn("SMLE MKIII（One）", ambiguous)
        self.assertIn("SMLE MKIII（Two）", ambiguous)
        self.assertNotIn("爆头", ambiguous)
        self.assertIn("未找到", format_details(entries, "pc", limit=5, equipment_name="SMLE"))
        match = format_details(entries, "pc", limit=5, equipment_name="highest")
        self.assertIn("Highest", match)
        self.assertIn("爆头率 15.00%", match)
        self.assertNotIn("SMLE", match)

    def test_message_length_cap(self) -> None:
        large_int = 10**18
        entries = parse_details(
            "weapons",
            {
                "weapons": [
                    WEAPON
                    | {
                        "weaponName": str(i) + "长" * 98,
                        "type": "类" * 64,
                        "kills": large_int,
                        "timeEquipped": large_int,
                        "headshotKills": large_int,
                        "killsPerMinute": large_int,
                    }
                    for i in range(10)
                ]
            },
        )
        reply = format_details(entries, "pc", limit=10)
        self.assertLessEqual(len(reply), MAX_DETAIL_MESSAGE)
        self.assertIn("/ 10 条", reply)

    def test_persona_id_has_signed_64_bit_range_and_a_distinct_syntax(self) -> None:
        self.assertEqual(parse_player("123456"), "123456")
        self.assertEqual(parse_player("#1"), 1)
        self.assertEqual(parse_player("#9223372036854775807"), 9223372036854775807)
        for value in (
            "#",
            "#0",
            "#-1",
            "#+1",
            "#01",
            "#1.0",
            "#１２",
            "#9223372036854775808",
            True,
            -1,
        ):
            with self.subTest(value=value), self.assertRaises(InvalidPersonaID):
                parse_player(value)


class DetailRequestsTests(unittest.IsolatedAsyncioTestCase):
    def make_service(self, handler, **config_values) -> BF1Service:
        config = Config(**config_values)
        client = GameToolsClient(config, transport=httpx.MockTransport(handler))
        service = BF1Service(client, AsyncMock(), config)
        self.addAsyncCleanup(service.aclose)
        return service

    async def test_each_endpoint_uses_its_query_contract_and_separate_cache(self) -> None:
        requests = []

        def respond(request):
            requests.append(request.url)
            payload = IDENTITY | RESPONSES[request.url.path.split("/")[-2]]
            return httpx.Response(
                200,
                json=payload | {"userName": request.url.params.get("name", IDENTITY["userName"])},
            )

        service = self.make_service(
            respond, battlefield_default_language="en-us", battlefield_default_platform="ps4"
        )
        for kind, path, raw in (
            ("stats", "stats", True),
            ("weapons", "weapons", True),
            ("vehicles", "vehicles", False),
            ("classes", "classes", False),
            ("modes", "gamemode", True),
        ):
            first = await service.query_for(None, kind, "#794397421")
            self.assertIs(first, await service.query_for(None, kind, "#794397421"))
            expected = {"playerid": "794397421", "platform": "ps4", "lang": "en-us"}
            if raw:
                expected["format_values"] = "false"
            self.assertEqual(dict(requests[-1].params), expected)
            self.assertEqual(requests[-1].path, f"/bf1/{path}/")
        self.assertEqual(len(requests), 5)
        await service.query_for(None, "vehicles", "794397421")
        self.assertEqual(
            dict(requests[-1].params), {"name": "794397421", "platform": "ps4", "lang": "en-us"}
        )
        service.language = "zh-cn"
        await service.query_for(None, "vehicles", "794397421")
        self.assertEqual(requests[-1].params["lang"], "zh-cn")
        service.platform = "pc"
        await service.query_for(None, "vehicles", "794397421")
        self.assertEqual(requests[-1].params["platform"], "pc")
        self.assertEqual(len(requests), 8)

    async def test_global_concurrency_and_shutdown_cancel_all_kinds(self) -> None:
        all_started = asyncio.Event()
        calls = 0
        cancelled = 0

        async def respond(request):
            nonlocal calls, cancelled
            calls += 1
            if calls == MAX_IN_FLIGHT:
                all_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled += 1

        service = self.make_service(respond)
        kinds = ("stats", "weapons", "vehicles", "classes", "modes")
        tasks = [
            asyncio.create_task(service.query_for(None, kinds[i % len(kinds)], f"Player{i}"))
            for i in range(MAX_IN_FLIGHT)
        ]
        try:
            await asyncio.wait_for(all_started.wait(), timeout=2)
            duplicate = asyncio.create_task(service.query_for(None, "stats", "Player0"))
            tasks.append(duplicate)
            await asyncio.sleep(0)
            with self.assertRaises(GameToolsError) as caught:
                await service.query_for(None, "weapons", "OtherPlayer")
            self.assertIs(caught.exception.reason, Failure.BUSY)
        finally:
            await service.aclose()
            results = await asyncio.gather(*tasks, return_exceptions=True)
        self.assertTrue(all(isinstance(result, asyncio.CancelledError) for result in results))
        self.assertEqual((calls, cancelled), (MAX_IN_FLIGHT, MAX_IN_FLIGHT))
        self.assertTrue(service.client.http.is_closed)

    async def test_network_error_retries_and_bad_data_does_not_cache(self) -> None:
        handler = AsyncMock(
            side_effect=[
                httpx.ConnectError("fixture"),
                httpx.Response(200, json=IDENTITY | {"weapons": [None]}),
                httpx.Response(200, json=IDENTITY | {"weapons": []}),
            ]
        )
        service = self.make_service(handler)
        with self.assertRaises(GameToolsError) as caught:
            await service.query_for(None, "weapons", "ExampleEAID")
        self.assertIs(caught.exception.reason, Failure.INVALID_DATA)
        self.assertEqual(handler.await_count, 2)
        first = await service.query_for(None, "weapons", "ExampleEAID")
        self.assertIs(first, await service.query_for(None, "weapons", "ExampleEAID"))
        self.assertEqual(first.entries, ())
        self.assertEqual(handler.await_count, 3)

    async def test_oversized_stream_is_closed_before_reading_tail(self) -> None:
        class Body(httpx.AsyncByteStream):
            closed = False

            async def __aiter__(self):
                yield b" " * MAX_RESPONSE_BYTES
                yield b"!"
                raise AssertionError("oversized tail should not be read")

            async def aclose(self):
                self.closed = True

        body = Body()
        handler = AsyncMock(
            side_effect=[
                httpx.Response(200, stream=body),
                httpx.Response(200, json=IDENTITY | RESPONSES["weapons"]),
            ]
        )
        service = self.make_service(handler)
        with self.assertRaises(GameToolsError) as caught:
            await service.query_for(None, "weapons", "ExampleEAID")
        self.assertIs(caught.exception.reason, Failure.INVALID_DATA)
        self.assertTrue(body.closed)
        self.assertEqual(handler.await_count, 1)
        self.assertEqual(
            (await service.query_for(None, "weapons", "ExampleEAID")).entries[0].name, "SMLE MKIII"
        )
