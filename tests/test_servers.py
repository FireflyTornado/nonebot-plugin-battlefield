import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from nonebot_plugin_battlefield.bf1 import MAX_IN_FLIGHT, BF1Service
from nonebot_plugin_battlefield.bf1_servers import (
    MAX_ROTATION_ROWS,
    MAX_SETTINGS_PER_GROUP,
    ServerQuery,
    ServerSearch,
    StatusQuery,
    parse_server_result,
)
from nonebot_plugin_battlefield.commands import InvalidQuery, parse_command
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.gametools import Failure, GameToolsClient, GameToolsError
from nonebot_plugin_battlefield.server_formatting import MAX_SERVER_MESSAGE, format_server_result

GAME_ID = "0011545730430276"
SERVER_ID = "64426502-1b9f-437f-8b95-f42d60394c91"
GAME_PARAMS = {"platform": "pc", "gameid": GAME_ID}
SUMMARY = {
    "prefix": "Example Server",
    "gameId": GAME_ID,
    "serverId": SERVER_ID,
    "region": "Asia",
    "currentMap": "Amiens",
    "mode": "Conquest",
    "playerAmount": 0,
    "maxPlayers": 64,
    "inQue": 0,
    "official": False,
    "url": "https://eaassets-a.akamaihd.net/battlelog/map.png",
}
DETAIL = {
    **SUMMARY,
    "maxPlayerAmount": 64,
    "currentMapImage": "https://eaassets-a.akamaihd.net/battlelog/map-detail.png",
    "inQueue": 0,
    "favorites": "0",
    "description": "Test\n[CQ:at,qq=10]",
    "platform": "pc",
    "rotation": [
        {"mapname": "Amiens", "mode": "Conquest", "index": 3},
        {"mapname": "Suez", "index": 1},
    ],
    "settings": {"Misc": {"HUD": "on"}, "Scales": {"BULLET DAMAGE": "2.0"}},
}
STATUS = {
    "regions": {
        "ALL": {
            "region": "ALL",
            "amounts": {
                "soldierAmount": 93,
                "serverAmount": 9,
                "diceSoldierAmount": 21,
                "diceServerAmount": 3,
                "communitySoldierAmount": 72,
                "communityServerAmount": 6,
                "queueAmount": 11,
                "spectatorAmount": 5,
            },
        },
        "Asia": {"region": "Asia", "amounts": {"soldierAmount": 5, "serverAmount": 2}},
        "OC": {"region": "OC", "amounts": {"soldierAmount": 0, "serverAmount": 0}},
        "NAm": {"region": "NAm", "amounts": {"soldierAmount": None, "serverAmount": 1}},
    }
}


class ServerCommandTests(unittest.TestCase):
    def test_search_inputs_and_modes(self) -> None:
        query = parse_command(
            '服务器 "Example Server" --region ASIA --platform PS4 --mode Operations --slots oneToFive --limit 10'
        )
        self.assertEqual(
            query,
            ServerSearch("Example Server", "ps4", "asia", 10, "BreakthroughLarge", "oneToFive"),
        )
        self.assertEqual(parse_command("servers Example Server"), ServerSearch("Example Server"))
        self.assertEqual(
            parse_command('servers "Example Server" --mode "Team Deathmatch"').mode,
            "TeamDeathMatch",
        )
        self.assertEqual(parse_command("服务器 Example --mode 征服").mode, "Conquest")

    def test_game_id_is_preserved_exactly(self) -> None:
        self.assertEqual(
            parse_command(f"服务器详情 {GAME_ID} --settings --platform xboxone"),
            ServerQuery(GAME_ID, "xboxone", "settings"),
        )
        self.assertEqual(
            parse_command("server 18446744073709551615").game_id, "18446744073709551615"
        )
        self.assertEqual(parse_command("在线 --platform pc"), StatusQuery("pc"))
        for invalid in ("#794397421", "0", "000", "-2", "１２", SERVER_ID, "1" * 21):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(InvalidQuery, "GameID"):
                parse_command(f"server {invalid}")

    def test_unknown_duplicate_and_invalid_options(self) -> None:
        for command, message in (
            ("servers --limit 5", "关键词"),
            ("servers https://example.test/api", "服务器名称"),
            ("servers /bf1/status/", "服务器名称"),
            ("servers A --bad x", "未知参数"),
            ("servers A --region eu --region nam", "只能填写一次"),
            ("servers A --limit", "缺少值"),
            ("servers A --limit 11", "1–10"),
            ("servers A --platform xbox", "平台"),
            ("servers A --region unknown", "地区"),
            ("servers A --mode Conquest,Rush", "无效的游戏模式"),
            ("servers A --slots 5", "空位"),
            ('servers "demo', "引号"),
            (f"server {GAME_ID} --rotation --settings", "只能使用一个"),
            ("status asia", "用法"),
            ("status --region asia", "未知参数"),
        ):
            with self.subTest(command=command), self.assertRaisesRegex(InvalidQuery, message):
                parse_command(command)


class ServerParserTests(unittest.TestCase):
    def test_search_order_zero_and_malformed_rows(self) -> None:
        rows = [
            SUMMARY,
            {"gameId": 12, "prefix": "Bad ID"},
            {
                "gameId": "22",
                "prefix": "Next",
                "playerAmount": 47,
                "maxPlayerAmount": 64,
                "inQue": False,
                "currentMap": [],
                "official": "false",
            },
            {"gameId": "33"},
        ]
        search = parse_server_result("servers", {"servers": rows}, {"platform": "pc"})
        self.assertEqual([server.game_id for server in search.servers], [GAME_ID, "22"])
        first, second = search.servers
        self.assertEqual(
            (first.players, first.queue, first.capacity, first.official), (0, 0, 64, False)
        )
        self.assertEqual((second.players, second.capacity), (47, 64))
        self.assertEqual((second.queue, second.official, second.map_name), (None, None, None))
        self.assertEqual(first.map_image_url, SUMMARY["url"])
        self.assertIsNone(second.map_image_url)
        reply = format_server_result(search, ServerSearch("Example"))
        self.assertLess(reply.index("Example Server"), reply.index("Next"))
        self.assertIn(f"GameID {GAME_ID}", reply)
        self.assertIn("玩家 0/64｜排队 0｜社区", reply)
        self.assertNotIn(SERVER_ID, reply)

    def test_empty_search_is_valid_but_unusable_structure_is_error(self) -> None:
        params = {"platform": "pc"}
        empty = parse_server_result("servers", {"servers": []}, params)
        self.assertIn("没有找到", format_server_result(empty, ServerSearch("No match")))
        for value in (None, {}, [False], [SUMMARY] * 65):
            with self.subTest(value=type(value)), self.assertRaises(GameToolsError) as caught:
                parse_server_result("servers", {"servers": value}, params)
            self.assertIs(caught.exception.reason, Failure.INVALID_DATA)

    def test_detail_ids_and_optional_views(self) -> None:
        result = parse_server_result("server", DETAIL, GAME_PARAMS)
        self.assertEqual(result.server_id, SERVER_ID)
        self.assertEqual(result.server.game_id, GAME_ID)
        self.assertEqual(result.server.map_image_url, DETAIL["currentMapImage"])
        self.assertEqual(result.favorites, 0)
        detail = format_server_result(result, ServerQuery(GAME_ID))
        self.assertIn(f"GameID {GAME_ID}\nServerID {SERVER_ID}", detail)
        self.assertIn("收藏 0", detail)
        self.assertIn("描述 Test [CQ:at,qq=10]", detail)
        self.assertNotIn("BULLET DAMAGE", detail)
        rotation = format_server_result(result, ServerQuery(GAME_ID, view="rotation"))
        self.assertIn("1. Amiens｜征服｜Conquest\n2. 苏伊士运河｜Suez", rotation)
        settings = format_server_result(result, ServerQuery(GAME_ID, view="settings"))
        self.assertIn("通用 · HUD on", settings)
        self.assertIn("倍率 · BULLET DAMAGE 2.0", settings)

    def test_partial_details_and_mismatched_id(self) -> None:
        result = parse_server_result(
            "server", {"prefix": "Partial", "favorites": "bad", "rotation": []}, GAME_PARAMS
        )
        default = format_server_result(result, ServerQuery(GAME_ID))
        for absent in ("ServerID", "收藏", "玩家", "排队", "描述"):
            self.assertNotIn(absent, default)
        self.assertIn(
            "轮换为空", format_server_result(result, ServerQuery(GAME_ID, view="rotation"))
        )
        self.assertIn("未提供", format_server_result(result, ServerQuery(GAME_ID, view="settings")))
        for payload in (
            {},
            DETAIL | {"gameId": "35"},
            DETAIL | {"gameId": True},
            DETAIL | {"platform": "ps4"},
        ):
            with self.assertRaises(GameToolsError):
                parse_server_result("server", payload, GAME_PARAMS)

    def test_description_and_optional_lists_are_bounded(self) -> None:
        result = parse_server_result(
            "server",
            DETAIL
            | {
                "description": "长" * 20000,
                "rotation": [{"mapname": "图" * 60}] * (MAX_ROTATION_ROWS + 5),
                "settings": {
                    "Misc": {f"Feature {i}": "x" * 60 for i in range(MAX_SETTINGS_PER_GROUP + 3)}
                },
            },
            GAME_PARAMS,
        )
        self.assertEqual(len(result.rotation), MAX_ROTATION_ROWS)
        self.assertEqual(len(result.settings), MAX_SETTINGS_PER_GROUP)
        self.assertLessEqual(len(result.description), 321)
        for view in (None, "rotation", "settings"):
            reply = format_server_result(result, ServerQuery(GAME_ID, view=view))
            self.assertLessEqual(len(reply), MAX_SERVER_MESSAGE)
            self.assertIn("受长度限制" if view else "…", reply)

    def test_status_uses_only_explicit_totals_and_classifications(self) -> None:
        value = parse_server_result("status", STATUS, {"platform": "xboxone"})
        reply = format_server_result(value, StatusQuery("xboxone"))
        self.assertIn("XBOXONE", reply)
        self.assertIn(
            "全球｜玩家 93 · 服务器 9｜官方 玩家 21 · 服务器 3｜社区 玩家 72 · 服务器 6", reply
        )
        self.assertIn("大洋洲｜玩家 0 · 服务器 0", reply)
        self.assertIn("北美洲｜服务器 1", reply)
        self.assertNotIn("欧洲", reply)
        self.assertNotIn("排队", reply)
        self.assertEqual(len(value.regions), 3)
        partial = parse_server_result(
            "status", {"regions": [STATUS["regions"]["Asia"]]}, {"platform": "ps4"}
        )
        self.assertIsNone(partial.total)
        self.assertIn("未提供该平台的全球总计", format_server_result(partial, StatusQuery("ps4")))
        for payload in (
            {},
            {"regions": []},
            {"regions": {"ALL": {"amounts": {"soldierAmount": True}}}},
        ):
            with self.assertRaises(GameToolsError):
                parse_server_result("status", payload, {"platform": "pc"})


class ServerResourceTests(unittest.IsolatedAsyncioTestCase):
    def service(self, transport, **settings) -> BF1Service:
        config = Config(**settings)
        service = BF1Service(
            GameToolsClient(config, transport=httpx.MockTransport(transport)), None, config
        )
        self.addAsyncCleanup(service.aclose)
        return service

    async def test_endpoint_parameters_and_cache_separation(self) -> None:
        received = []

        def respond(request):
            received.append(request.url)
            fixtures = {"servers": {"servers": []}, "detailedserver": DETAIL, "status": STATUS}
            return httpx.Response(200, json=fixtures[request.url.path.split("/")[-2]])

        service = self.service(respond, battlefield_default_language="en-us")
        search = ServerSearch("Example Server", "ps4", "asia", 10, "Conquest", "oneToFive")
        empty = await service.query_server(search)
        self.assertIs(empty, await service.query_server(search))
        self.assertEqual(
            dict(received[0].params),
            {
                "name": "Example Server",
                "platform": "ps4",
                "region": "asia",
                "limit": "10",
                "lang": "en-us",
                "gamemode_filters": "Conquest",
                "player_filters": "oneToFive",
            },
        )
        self.assertEqual([url.path for url in received], ["/bf1/servers/"])
        for different in (
            ServerSearch("Other", "ps4", "asia", 10, "Conquest", "oneToFive"),
            ServerSearch("Example Server", "pc", "asia", 10, "Conquest", "oneToFive"),
            ServerSearch("Example Server", "ps4", "eu", 10, "Conquest", "oneToFive"),
            ServerSearch("Example Server", "ps4", "asia", 5, "Conquest", "oneToFive"),
            ServerSearch("Example Server", "ps4", "asia", 10, "Rush", "oneToFive"),
            ServerSearch("Example Server", "ps4", "asia", 10, "Conquest", "none"),
        ):
            self.assertIsNot(empty, await service.query_server(different))
        service.language = "zh-cn"
        self.assertIsNot(empty, await service.query_server(search))
        self.assertEqual(len(received), 8)
        default = await service.query_server(ServerQuery(GAME_ID))
        self.assertEqual(
            dict(received[-1].params), {"platform": "pc", "gameid": GAME_ID, "lang": "zh-cn"}
        )
        self.assertIs(default, await service.query_server(ServerQuery(GAME_ID, view="rotation")))
        self.assertIs(default, await service.query_server(ServerQuery(GAME_ID, view="settings")))
        self.assertEqual(len(received), 9)
        for platform in ("pc", "ps4", "xboxone"):
            value = await service.query_server(StatusQuery(platform))
            self.assertEqual(value.platform, platform)
            self.assertEqual(dict(received[-1].params), {"platform": platform})
        self.assertEqual(len(received), 12)

    async def test_ttls_and_shared_cache_capacity(self) -> None:
        def respond(request):
            fixtures = {
                "stats": {"rank": 1, "userName": "DemoPlayer", "id": 1},
                "servers": {"servers": []},
                "status": STATUS,
            }
            return httpx.Response(200, json=fixtures[request.url.path.split("/")[-2]])

        service = self.service(respond)
        with patch("nonebot_plugin_battlefield.bf1.monotonic", return_value=100) as clock:
            player = await service.get_stats("DemoPlayer")
            servers = await service.query_server(ServerSearch("Example"))
            status = await service.query_server(StatusQuery())
            clock.return_value = 109
            self.assertIs(servers, await service.query_server(ServerSearch("Example")))
            clock.return_value = 110
            self.assertIsNot(servers, await service.query_server(ServerSearch("Example")))
            self.assertIs(status, await service.query_server(StatusQuery()))
            clock.return_value = 130
            self.assertIsNot(status, await service.query_server(StatusQuery()))
            self.assertIs(player, await service.get_stats("DemoPlayer"))
            clock.return_value = 160
            self.assertIsNot(player, await service.get_stats("DemoPlayer"))

        service = self.service(respond)
        with patch("nonebot_plugin_battlefield.bf1.CACHE_SIZE", 2):
            player = await service.get_stats("DemoPlayer")
            servers = await service.query_server(ServerSearch("Example"))
            await service.query_server(StatusQuery())
            self.assertIs(servers, await service.query_server(ServerSearch("Example")))
            self.assertIsNot(player, await service.get_stats("DemoPlayer"))

    async def test_global_concurrency_singleflight_and_shutdown(self) -> None:
        calls = 0
        all_started = asyncio.Event()

        async def respond(request):
            nonlocal calls
            calls += 1
            if calls == MAX_IN_FLIGHT:
                all_started.set()
            await asyncio.Event().wait()

        service = self.service(respond)
        tasks = [
            asyncio.create_task(service.get_stats(f"Player{i}")) for i in range(MAX_IN_FLIGHT - 1)
        ]
        tasks.append(asyncio.create_task(service.query_server(StatusQuery())))
        try:
            await asyncio.wait_for(all_started.wait(), timeout=2)
            tasks.append(asyncio.create_task(service.query_server(StatusQuery("pc"))))
            await asyncio.sleep(0)
            with self.assertRaises(GameToolsError) as caught:
                await service.query_server(ServerSearch("Another"))
            self.assertIs(caught.exception.reason, Failure.BUSY)
        finally:
            await service.aclose()
            results = await asyncio.gather(*tasks, return_exceptions=True)
        self.assertTrue(all(isinstance(result, asyncio.CancelledError) for result in results))
        self.assertEqual(calls, MAX_IN_FLIGHT)
        self.assertTrue(service.client.http.is_closed)

    async def test_429_global_and_network_and_404_failures_not_cached(self) -> None:
        handler = AsyncMock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "5"}),
                httpx.ReadTimeout("timeout"),
                httpx.ConnectError("network"),
                httpx.Response(404, json={"errors": ["server not found"]}),
                httpx.Response(200, json=DETAIL),
            ]
        )
        service = self.service(handler)
        with patch("nonebot_plugin_battlefield.gametools.monotonic", return_value=100) as clock:
            for query in (
                lambda: service.query_server(StatusQuery()),
                lambda: service.get_stats("DemoPlayer"),
            ):
                with self.assertRaises(GameToolsError) as caught:
                    await query()
                self.assertIs(caught.exception.reason, Failure.RATE_LIMITED)
            self.assertEqual(handler.await_count, 1)
            clock.return_value = 105
            request = ServerQuery(GAME_ID)
            for expected in (Failure.API_UNAVAILABLE, Failure.NOT_FOUND):
                with self.assertRaises(GameToolsError) as caught:
                    await service.query_server(request)
                self.assertIs(caught.exception.reason, expected)
            self.assertEqual((await service.query_server(request)).server_id, SERVER_ID)
            self.assertEqual(handler.await_count, 5)

    async def test_zero_ttl_still_supported_for_server_and_status(self) -> None:
        handler = AsyncMock(
            side_effect=[
                httpx.Response(200, json={"servers": []}),
                httpx.Response(200, json={"servers": []}),
                httpx.Response(200, json=STATUS),
                httpx.Response(200, json=STATUS),
            ]
        )
        service = self.service(
            handler, battlefield_server_cache_ttl=0, battlefield_status_cache_ttl=0
        )
        for query in (ServerSearch("Example"), StatusQuery()):
            self.assertIsNot(await service.query_server(query), await service.query_server(query))
        self.assertEqual(handler.await_count, 4)
