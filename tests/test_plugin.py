import base64
import sqlite3
import tempfile
import unittest
from functools import partial
from os import environ
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from nonebot import get_adapter, get_plugin_config
from nonebot.adapters.onebot.v11 import (
    Adapter,
    Bot,
    GroupMessageEvent,
    Message,
    PrivateMessageEvent,
)
from nonebot.adapters.onebot.v11.exception import ActionFailed, NetworkError
from nonebot.config import Config as DriverConfig
from nonebot.message import handle_event

from nonebot_plugin_battlefield.bf1_vehicles import MODEL_ROSTER
from nonebot_plugin_battlefield.bf_manager import BFManagerClient
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.database import BindingDatabase
from nonebot_plugin_battlefield.gametools import GameToolsClient
from tests import driver, plugin


class PluginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db_path = Path(temp.name) / "bindings.sqlite3"
        self.db = BindingDatabase(self.db_path)
        self.names = []
        self.requests = []
        identities = {}

        def respond(request):
            self.requests.append(request.url)
            name = request.url.params.get("name", "PersonaPlayer")
            self.names.append(name)
            if name == "MissingPlayer":
                return httpx.Response(404, json={"errors": ["Player not found"]})
            kind = request.url.path.split("/")[-2]
            if kind == "servers":
                rows = [{"gameId": "12345678901234", "prefix": "Public server", "inQue": 0}]
                return httpx.Response(200, json={"servers": [] if name == "Empty" else rows})
            if kind == "detailedserver":
                identifier = request.url.params["gameid"]
                if identifier == "1":
                    return httpx.Response(404, json={"errors": ["server not found"]})
                return httpx.Response(
                    200,
                    json={
                        "gameId": identifier,
                        "prefix": "Public server",
                        "serverId": "fixture-guid",
                        "description": "[CQ:at,qq=99]",
                        "rotation": [{"mapname": "Amiens"}],
                        "settings": {"Misc": {"HUD": "on"}},
                    },
                )
            if kind == "status":
                if request.url.params["platform"] == "ps4":
                    return httpx.Response(
                        404, json={"errors": ["Error connecting to the database"]}
                    )
                return httpx.Response(
                    200,
                    json={"regions": {"ALL": {"amounts": {"soldierAmount": 3, "serverAmount": 1}}}},
                )
            if "playerid" in request.url.params:
                persona_id = int(request.url.params["playerid"])
                name = identities.get(persona_id, "PersonaPlayer")
            else:
                persona_id = next(
                    (key for key, value in identities.items() if value == name), 1 + len(identities)
                )
                identities[persona_id] = name
            details = {
                "all": {
                    "kills": 888,
                    "weapons": [{"weaponName": "Aggregate only", "kills": 9}],
                    "vehicles": [],
                    "classes": [],
                    "gamemodes": [],
                },
                "weapons": {
                    "weapons": [
                        {"weaponName": "SMLE MKIII", "kills": 99, "accuracy": 22.5},
                        *({"weaponName": f"Weapon {n}", "kills": n} for n in range(1, 11)),
                        {"weaponName": "[CQ:at,qq=99]", "kills": 1},
                    ]
                },
                "vehicles": {"vehicles": [{"vehicleName": "Heavy Tank", "kills": 20}]},
                "classes": {"classes": [{"className": "Scout", "score": 42}]},
                "gamemode": {"gamemodes": [{"gamemodeName": "Operations", "wins": 3, "losses": 1}]},
                "stats": {"rank": 75, "kills": 240},
            }
            if name == "CategoryPlayer" and kind == "vehicles":
                details["vehicles"] = {
                    "vehicles": [
                        {
                            "vehicleName": f"Model {index}",
                            "kills": 100,
                            "destroyed": 2,
                            "timeIn": 4000,
                            "image": f"https://eaassets-a.akamaihd.net/a/{key}",
                        }
                        for index, key in enumerate(
                            key for members in MODEL_ROSTER.values() for key in members
                        )
                    ]
                }
            return httpx.Response(200, json={"userName": name, "id": persona_id, **details[kind]})

        self.enterContext(patch.object(plugin.module, "database", self.db))
        original_config = plugin.module.config
        self.enterContext(
            patch.object(
                plugin.module,
                "config",
                original_config.model_copy(update={"battlefield_output_mode": "text"}),
            )
        )
        self.enterContext(patch.object(plugin.module, "_image_config", plugin.module.config))
        self.enterContext(
            patch.object(
                plugin.module,
                "GameToolsClient",
                partial(GameToolsClient, transport=httpx.MockTransport(respond)),
            )
        )
        self.bot = Bot(get_adapter(Adapter), "10000")
        self.sender = self.enterContext(patch.object(self.bot, "send", new_callable=AsyncMock))

    async def start_plugin(self) -> None:
        await plugin.module.startup()
        self.addAsyncCleanup(plugin.module.shutdown)

    async def test_bf_manager_accepts_dotenv_key_with_process_override(self):
        dotenv = self.db_path.with_name(".env")
        dotenv.write_text(
            "BATTLEFIELD_BF_MANAGER_ENABLED=true\n"
            "BATTLEFIELD_BF_MANAGER_API_KEY=dotenv-test-token\n",
            encoding="utf-8",
        )
        with patch.dict(environ):
            environ.pop("BATTLEFIELD_BF_MANAGER_API_KEY", None)
            host_config = DriverConfig(_env_file=dotenv)
            with patch(
                "nonebot.plugin.get_driver", return_value=SimpleNamespace(config=host_config)
            ):
                settings = get_plugin_config(Config)
            self.enterContext(patch.object(plugin.module, "config", settings))
            await self.start_plugin()
        provider = plugin.module.bf1_service._shadow_provider
        self.assertIsNotNone(provider)
        self.assertEqual(provider._client._key.get_secret_value(), "dotenv-test-token")
        self.assertNotIn("dotenv-test-token", repr(settings))
        self.assertNotIn("dotenv-test-token", settings.model_dump_json())
        await plugin.module.shutdown()
        with patch.dict(environ, {"BATTLEFIELD_BF_MANAGER_API_KEY": ""}):
            await self.start_plugin()
        self.assertIsNone(plugin.module.bf1_service._shadow_provider)
        await plugin.module.shutdown()
        with patch.dict(environ, {"BATTLEFIELD_BF_MANAGER_API_KEY": "process-test-token"}):
            await self.start_plugin()
        provider = plugin.module.bf1_service._shadow_provider
        self.assertIsNotNone(provider)
        self.assertEqual(provider._client._key.get_secret_value(), "process-test-token")

    async def test_vehicle_category_command_reuses_model_data(self):
        await self.start_plugin()
        category = await self.message("/bf1 vehicles CategoryPlayer --by-category --text")
        self.assertIn("击杀 900", category)
        self.assertIn("★ 9", category)
        model = await self.message('/bf1 vehicles CategoryPlayer --name "Model 0" --text')
        self.assertIn("Model 0｜击杀 100", model)
        self.assertEqual(len(self.requests), 1)
        missing = await self.message("/bf1 vehicles Incomplete --by-category --text")
        self.assertIn("无法验证载具类别汇总", missing)

    async def message(
        self, text: str, *, group_id=None, user_id=10001, anonymous=False, send_count=1
    ) -> str:
        kwargs = dict(
            time=0,
            self_id=10000,
            post_type="message",
            message_id=1,
            user_id=user_id,
            raw_message=text,
            message=Message(text),
            original_message=Message(text),
            sub_type="anonymous" if anonymous else "normal",
            font=0,
            sender={},
        )
        if group_id is None:
            event = PrivateMessageEvent(message_type="private", **kwargs)
        else:
            event = GroupMessageEvent(message_type="group", group_id=group_id, **kwargs)
        self.sender.reset_mock()
        await handle_event(self.bot, event)
        self.assertEqual(self.sender.await_count, send_count)
        return str(self.sender.call_args.kwargs["message"]) if send_count else ""

    def enable_images(self, **settings) -> None:
        config = plugin.module.config.model_copy(
            update={
                "battlefield_output_mode": "image",
                "battlefield_image_cache_dir": self.db_path.parent / "assets",
                **settings,
            }
        )
        self.enterContext(patch.object(plugin.module, "config", config))
        self.enterContext(patch.object(plugin.module, "_image_config", config))

    async def test_image_onebot_routes_and_snapshot_reuse(self) -> None:
        self.enable_images()
        await self.start_plugin()
        images = plugin.module.image_service
        self.assertIsNotNone(images)
        await self.message("/bf1 stats DemoPlayer")
        sent = Message(self.sender.call_args.kwargs["message"])
        self.assertEqual(sent[0].type, "image")
        value = sent[0].data["file"]
        self.assertTrue(value.startswith("base64://"))
        self.assertEqual(base64.b64decode(value[9:])[:8], b"\x89PNG\r\n\x1a\n")
        await self.message('/bf1 武器 DemoPlayer --name "Aggregate only"')
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[-1].path, "/bf1/all/")
        self.assertIn("击杀 240", await self.message("/bf1 stats DemoPlayer --text"))
        self.assertEqual(self.requests[-1].path, "/bf1/stats/")
        self.assertIn("SMLE MKIII", await self.message("/bf1 weapons DemoPlayer --text"))
        self.assertEqual(self.requests[-1].path, "/bf1/weapons/")
        await self.message("/bf1 servers Public")
        self.assertEqual(Message(self.sender.call_args.kwargs["message"])[0].type, "image")
        await self.message("/bf1 server 12345678901234 --settings")
        self.assertEqual(Message(self.sender.call_args.kwargs["message"])[0].type, "image")
        await plugin.module.shutdown()
        self.assertTrue(images.assets.http.is_closed)
        self.assertEqual(images.pending, 0)

    async def test_image_send_fallback_only_on_explicit_failure(self) -> None:
        self.enable_images()
        await self.start_plugin()
        self.sender.side_effect = [ActionFailed(retcode=100), {}]
        response = await self.message("/bf1 stats DemoPlayer", send_count=2)
        self.assertIn("击杀 888", response)
        self.assertEqual(len(self.requests), 1)
        self.sender.side_effect = NetworkError("ambiguous result")
        await self.message("/bf1 stats DemoPlayer")
        self.assertEqual(len(self.requests), 1)

    async def test_enabled_provider_routes_onebot_text_image_and_render_failure(self) -> None:
        self.enable_images(battlefield_bf_manager_enabled=True)
        calls = []

        def bfm(request):
            calls.append(request.url.path)
            if request.url.path.endswith("/weapons"):
                return httpx.Response(503)
            return httpx.Response(
                200, json={"summary": {"persona_id": 123, "kills": 7, "deaths": 0}}
            )

        with (
            patch.dict(environ, {"BATTLEFIELD_BF_MANAGER_API_KEY": "process-test-token"}),
            patch(
                "nonebot_plugin_battlefield.bf1.BFManagerClient",
                partial(BFManagerClient, transport=httpx.MockTransport(bfm)),
            ),
        ):
            await self.start_plugin()
        text = await self.message("/bf1 stats #123 --text", group_id=1)
        self.assertIn("数据来源 bf-manager", text)
        self.assertIn("死亡 0", text)
        self.assertEqual(self.requests, [])
        with patch.object(plugin.module.image_service, "image", AsyncMock(return_value=None)):
            text = await self.message("/bf1 stats #123", group_id=1)
            self.assertIn("击杀 7", text)
            self.assertIn("数据来源 bf-manager", text)
        text = await self.message("/bf1 weapons #123 --text", group_id=1)
        self.assertIn("GameTools（备用）", text)
        self.assertCountEqual(
            [req.path for req in self.requests], ["/bf1/weapons/", "/bf1/vehicles/"]
        )
        path = "/api/v1/bf1/stats/123"
        self.assertCountEqual(calls, [path] * 2 + [path + "/weapons"] * 2 + [path + "/vehicles"])

    async def test_enabled_binding_persistence_through_onebot_and_restart(self) -> None:
        settings = {
            "battlefield_bf_manager_enabled": True,
            "battlefield_bf_manager_persist_bindings": True,
        }
        self.enterContext(
            patch.object(plugin.module, "config", plugin.module.config.model_copy(update=settings))
        )
        calls = []

        def bfm(request):
            path = request.url.path
            calls.append(path)
            identity = {"persona_id": 123, "display_name": "DemoPlayer"}
            if path.endswith("players/search"):
                content = {"personas": [identity]}
            elif "/players/" in path:
                content = identity
            else:
                content = {"summary": {"persona_id": 123, "kills": 5, "deaths": 1}}
            return httpx.Response(200, json=content)

        with (
            patch.dict(environ, {"BATTLEFIELD_BF_MANAGER_API_KEY": "process-test-token"}),
            patch(
                "nonebot_plugin_battlefield.bf1.BFManagerClient",
                partial(BFManagerClient, transport=httpx.MockTransport(bfm)),
            ),
        ):
            await self.start_plugin()
            self.assertIn("已绑定", await self.message("/bfbind DemoPlayer", group_id=1))
            self.assertEqual(calls, [])
            self.assertIn("击杀 5", await self.message("/bf1 stats --text", group_id=1))
            self.assertEqual(len(calls), 3)
            await plugin.module.shutdown()
            await self.start_plugin()
            calls.clear()
            self.assertIn("bf-manager", await self.message("/bf1 stats --text", group_id=1))
            self.assertEqual(calls, ["/api/v1/bf1/stats/123"])
            self.assertEqual(self.requests, [])

    async def test_missing_font_uses_text_without_an_extra_request(self) -> None:
        self.enable_images(battlefield_image_font_path=self.db_path.parent / "missing.ttf")
        await self.start_plugin()
        response = await self.message("/bf1 stats DemoPlayer")
        self.assertIn("击杀 888", response)
        self.assertEqual([req.path for req in self.requests], ["/bf1/all/"])

    async def test_repeated_startup_releases_previous_clients(self):
        self.enable_images()
        await self.start_plugin()
        api = plugin.module.bf1_service.client
        images = plugin.module.image_service
        await plugin.module.startup()
        self.assertTrue(api.http.is_closed and images.assets.http.is_closed)
        self.assertFalse(plugin.module.bf1_service.client.http.is_closed)

    async def test_plugin_loads_with_host_driver_and_runs_lifecycle(self) -> None:
        self.assertEqual(plugin.name, "nonebot_plugin_battlefield")
        self.assertEqual(plugin.metadata.supported_adapters, {"~onebot.v11"})
        self.assertEqual(len(plugin.matcher), 5)
        async with driver._lifespan:
            self.assertTrue(self.db_path.exists())
            service = plugin.module.bf1_service
            self.assertIsNotNone(service)
        self.assertTrue(service.client.http.is_closed)
        self.assertIsNone(plugin.module.bf1_service)

    async def test_commands_through_real_onebot_matchers(self) -> None:
        await self.start_plugin()
        help_text = await self.message("/bfhelp")
        for command in ("/bfbind", "/bfunbind", "/bfme", "/bf1 stats", "/bfhelp"):
            self.assertIn(command, help_text)
        self.assertIn("/bfbind <EAID>", await self.message("/bf1 stats"))
        self.assertEqual(self.names, [])
        self.assertIn("玩家 OtherPlayer", await self.message("/bf1 stats OtherPlayer"))
        self.assertIn("还没有绑定", await self.message("/bfme"))
        self.assertIn(
            "已绑定 EAID DemoPlayer", await self.message("/bfbind DemoPlayer", group_id=1)
        )
        self.assertIn("当前绑定 EAID DemoPlayer", await self.message("/bfme", group_id=2))
        reply = await self.message("/bf1 stats")
        self.assertIn("玩家 DemoPlayer", reply)
        self.assertIn("等级 75", reply)
        self.assertIn("击杀 240", reply)
        self.assertIn("玩家 OtherPlayer", await self.message("/bf1 stats OtherPlayer"))
        self.assertIn("当前绑定 EAID DemoPlayer", await self.message("/bfme"))
        self.assertIn("还没有绑定", await self.message("/bfme", user_id=10002))
        self.assertIn("已将绑定更新", await self.message("/bfbind NextPlayer"))
        self.assertIn("你已绑定 EAID NextPlayer", await self.message("/bfbind NextPlayer"))
        self.assertIn("已解除", await self.message("/bfunbind"))
        self.assertIn("还没有绑定", await self.message("/bfunbind"))

    async def test_text_matchers_keep_their_routes_with_a_warm_aggregate(self) -> None:
        await self.start_plugin()
        self.assertIn("已绑定", await self.message("/bfbind DemoPlayer"))
        service = plugin.module.bf1_service
        aggregate = await service.aggregate_for(("OneBot V11", "10001"))
        self.assertEqual(aggregate.stats.kills, 888)
        self.assertIn("击杀 240", await self.message("/bf1 战绩"))
        self.assertIn("SMLE MKIII", await self.message("/bf1 武器"))
        self.assertIn("Heavy Tank", await self.message("/bf1 载具"))
        self.assertIn("Scout", await self.message("/bf1 兵种"))
        self.assertIn("Operations", await self.message("/bf1 模式"))
        self.assertEqual(
            [url.path for url in self.requests],
            [
                "/bf1/all/",
                "/bf1/stats/",
                "/bf1/weapons/",
                "/bf1/vehicles/",
                "/bf1/classes/",
                "/bf1/gamemode/",
            ],
        )

    async def test_usage_errors_not_found_and_anonymous_messages(self) -> None:
        await self.start_plugin()
        self.assertIn("用法 /bfbind", await self.message("/bfbind"))
        self.assertIn("EAID 应为", await self.message("/bfbind abc"))
        self.assertIn("用法 /bf1 stats", await self.message("/bf1 stats A B"))
        self.assertIn("用法 /bf1 stats", await self.message("/bf1 stats [CQ:at,qq=1]"))
        self.assertEqual(self.names, [])
        self.assertIn("找不到", await self.message("/bf1 stats MissingPlayer"))
        self.assertIn(
            "匿名消息", await self.message("/bfbind DemoPlayer", group_id=1, anonymous=True)
        )
        result = await self.message("/bf1 stats DemoPlayer", group_id=1, anonymous=True)
        self.assertIn("玩家 DemoPlayer", result)

    async def test_database_failure_is_translated(self) -> None:
        await self.start_plugin()
        with patch.object(self.db, "get", side_effect=sqlite3.OperationalError("test error")):
            self.assertIn("账户数据库暂时不可用", await self.message("/bfme"))

    async def test_new_commands_aliases_lookup_and_help(self) -> None:
        await self.start_plugin()
        help_text = await self.message("/bfhelp")
        for item in ("weapons", "vehicles", "classes", "modes", "#PersonaID", "--name", "--limit"):
            self.assertIn(item, help_text)
        self.assertIn("/bfbind <EAID>", await self.message("/bf1 weapons"))
        self.assertEqual(self.requests, [])
        self.assertIn("已绑定", await self.message("/bfbind DemoPlayer"))
        for english, chinese, path, sample in (
            ("stats", "战绩", "stats", "等级 75"),
            ("weapons", "武器", "weapons", "SMLE MKIII"),
            ("vehicles", "载具", "vehicles", "Heavy Tank"),
            ("classes", "兵种", "classes", "Scout"),
            ("modes", "模式", "gamemode", "胜率 75.00%"),
        ):
            with self.subTest(english=english):
                reply = await self.message(f"/bf1 {english}")
                self.assertIn(sample, reply)
                self.assertEqual(reply, await self.message(f"/bf1 {chinese}"))
                self.assertEqual(self.requests[-1].path, f"/bf1/{path}/")
                identity_key = "name" if english == "stats" else "playerid"
                self.assertEqual(
                    self.requests[-1].params[identity_key],
                    "DemoPlayer" if english == "stats" else "1",
                )
        self.assertEqual(len(self.requests), 5)
        self.assertIn("玩家 PersonaPlayer", await self.message("/bf1 stats #794397421"))
        self.assertEqual(self.requests[-1].params["playerid"], "794397421")
        self.assertNotIn("name", self.requests[-1].params)
        reply = await self.message('/bf1 vehicles OtherPlayer --name "Heavy Tank"')
        self.assertIn("玩家 OtherPlayer", reply)
        self.assertIn("Heavy Tank", reply)
        self.assertEqual(self.requests[-1].params["name"], "OtherPlayer")
        self.assertIn("当前绑定 EAID DemoPlayer", await self.message("/bfme"))

    async def test_equipment_views_share_cache_and_render_plain_text(self) -> None:
        await self.start_plugin()
        top = await self.message("/bf1 weapons ExampleEAID")
        self.assertEqual(len([line for line in top.splitlines() if ". " in line]), 10)
        top_ten = await self.message("/bf1 weapons ExampleEAID --limit 10")
        self.assertEqual(len([line for line in top_ten.splitlines() if ". " in line]), 10)
        exact = await self.message('/bf1 武器 ExampleEAID --name "smle mkiii"')
        self.assertIn("命中率 22.50%", exact)
        self.assertNotIn("Weapon 10", exact)
        self.assertIn("未找到", await self.message('/bf1 weapons ExampleEAID --name "SMLE"'))
        text = await self.message('/bf1 weapons ExampleEAID --name "&#91;CQ:at,qq=99&#93;"')
        self.assertIn("CQ:at", text)
        segment = self.sender.call_args.kwargs["message"]
        self.assertTrue(segment.is_text())
        self.assertIn("[CQ:at,qq=99]", segment.data["text"])
        self.assertEqual(len(self.requests), 1)

    async def test_invalid_options_and_persona_fail_before_request(self) -> None:
        await self.start_plugin()
        cases = (
            ("/bf1 vehicles #0", "Persona ID"),
            ("/bf1 modes #9223372036854775808", "Persona ID"),
            ("/bf1 weapons --limit 11", "1–10"),
            ("/bf1 weapons --cols 1", "装备查询"),
            ("/bf1 vehicles --rows 5", "装备查询"),
            ("/bf1 weapons ExampleEAID --limit 0", "1–10"),
            ("/bf1 weapons --name SMLE MKIII", "完整装备名称"),
            ('/bf1 weapons --name "SMLE MKIII', "引号"),
            ('/bf1 weapons --name "SMLE MKIII" --limit 5', "一个选项"),
            ("/bf1 classes --limit 2", "用法"),
            ("/bf1 vehicles --bogus x", "装备查询"),
        )
        for command, hint in cases:
            with self.subTest(command=command):
                self.assertIn(hint, await self.message(command))
        self.assertEqual(self.requests, [])

    async def test_server_commands_without_binding(self) -> None:
        await self.start_plugin()
        self.assertIn("还没有绑定", await self.message("/bf1 stats"))
        help_text = await self.message("/bfhelp")
        for command in ("/bf1 servers", "/bf1 server", "/bf1 status"):
            self.assertIn(command, help_text)
        command = '"Public server" --region asia --platform xboxone --mode Conquest --limit 10'
        search = await self.message(f"/bf1 服务器 {command}")
        self.assertIn("GameID 12345678901234", search)
        self.assertEqual(search, await self.message(f"/bf1 servers {command}"))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[-1].path, "/bf1/servers/")
        self.assertEqual(self.requests[-1].params["name"], "Public server")
        self.assertEqual(self.requests[-1].params["limit"], "10")
        self.assertIn("没有找到", await self.message("/bf1 servers Empty"))
        detail = await self.message("/bf1 server 12345678901234", group_id=1, anonymous=True)
        self.assertIn("ServerID fixture-guid", detail)
        segment = self.sender.call_args.kwargs["message"]
        self.assertTrue(segment.is_text())
        self.assertIn("[CQ:at,qq=99]", segment.data["text"])
        self.assertIn("Amiens", await self.message("/bf1 服务器详情 12345678901234 --rotation"))
        self.assertIn("HUD on", await self.message("/bf1 server 12345678901234 --settings"))
        self.assertEqual(len(self.requests), 3)
        self.assertNotIn("name", self.requests[-1].params)
        status = await self.message("/bf1 在线 --platform xboxone")
        self.assertIn("全球｜玩家 3 · 服务器 1", status)
        self.assertEqual(status, await self.message("/bf1 status --platform xboxone"))

    async def test_server_errors_distinguish_invalid_id_expired_id_and_status_failure(self) -> None:
        await self.start_plugin()
        self.assertIn("GameID", await self.message("/bf1 server #1234"))
        self.assertIn("关键词", await self.message("/bf1 servers"))
        self.assertEqual(self.requests, [])
        self.assertIn("GameID 已失效", await self.message("/bf1 server 1"))
        self.assertIn("GameTools 暂时不可用", await self.message("/bf1 status --platform ps4"))

    async def test_server_query_remains_available_if_binding_database_fails(self) -> None:
        with patch.object(self.db, "initialize", side_effect=sqlite3.OperationalError("fixture")):
            await self.start_plugin()
        self.assertIn("数据库暂时不可用", await self.message("/bfme"))
        self.assertIn("数据库暂时不可用", await self.message("/bf1 stats"))
        self.assertIn("在线状态", await self.message("/bf1 status"))
