import sqlite3
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from nonebot import get_adapter
from nonebot.adapters.onebot.v11 import (
    Adapter,
    Bot,
    GroupMessageEvent,
    Message,
    PrivateMessageEvent,
)
from nonebot.message import handle_event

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

        def respond(request):
            name = request.url.params["name"]
            self.names.append(name)
            if name == "MissingPlayer":
                return httpx.Response(404, json={"errors": ["Player not found"]})
            return httpx.Response(200, json={"userName": name, "rank": 75, "kills": 240})

        self.enterContext(patch.object(plugin.module, "database", self.db))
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

    async def message(self, text: str, *, group_id=None, user_id=10001, anonymous=False) -> str:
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
        self.sender.assert_awaited_once()
        return str(self.sender.call_args.kwargs["message"])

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
