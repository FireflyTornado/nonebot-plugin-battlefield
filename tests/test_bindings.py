import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from nonebot_plugin_battlefield.bindings import BindingService, InvalidEAID
from nonebot_plugin_battlefield.database import APPLICATION_ID, SCHEMA_VERSION, BindingDatabase

USER = ("OneBot V11", "10001")


class BindingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "battlefield" / "bindings.sqlite3"
        self.database = BindingDatabase(self.path)
        await self.database.initialize()
        self.bindings = BindingService(self.database)

    async def test_bind_reload_duplicate_and_rebind(self) -> None:
        self.assertIsNone(await self.bindings.get(USER))
        self.assertEqual(await self.bindings.bind(USER, "First_Player"), "created")
        replacement = BindingDatabase(self.path)
        await replacement.initialize()
        self.assertEqual(await replacement.get(USER), "First_Player")
        self.assertEqual(await self.bindings.bind(USER, "First_Player"), "unchanged")
        self.assertEqual(await self.bindings.bind(USER, "Second-Player"), "replaced")
        self.assertEqual(await replacement.get(USER), "Second-Player")

    async def test_unbind_twice(self) -> None:
        await self.bindings.bind(USER, "First_Player")
        self.assertTrue(await self.bindings.unbind(USER))
        self.assertIsNone(await self.bindings.get(USER))
        self.assertFalse(await self.bindings.unbind(USER))

    async def test_user_and_adapter_isolation_with_shared_eaid(self) -> None:
        another_user = ("OneBot V11", "10002")
        same_id_other_adapter = ("Other", "10001")
        for user in (USER, another_user, same_id_other_adapter):
            self.assertEqual(await self.bindings.bind(user, "SharedPlayer"), "created")
        await self.bindings.unbind(USER)
        self.assertEqual(await self.bindings.get(another_user), "SharedPlayer")
        self.assertEqual(await self.bindings.get(same_id_other_adapter), "SharedPlayer")

    async def test_invalid_inputs_preserve_existing_binding(self) -> None:
        await self.bindings.bind(USER, "First_Player")
        for invalid in ("", "abc", "A" * 17, "用户账户", "Two Words", "----", "abc!", "a\nbcd"):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidEAID):
                await self.bindings.bind(USER, invalid)
        self.assertEqual(await self.bindings.get(USER), "First_Player")

    async def test_concurrent_binding_and_schema(self) -> None:
        names = [f"Player{index:02}" for index in range(20)]
        results = await asyncio.gather(*(self.bindings.bind(USER, name) for name in names))
        self.assertEqual(results.count("created"), 1)
        self.assertEqual(results.count("replaced"), 19)
        self.assertIn(await self.bindings.get(USER), names)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM bindings").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA application_id").fetchone()[0], APPLICATION_ID)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)

    async def test_initialization_rejects_foreign_and_future_databases(self) -> None:
        foreign = self.path.with_name("foreign.sqlite3")
        with closing(sqlite3.connect(foreign)) as conn, conn:
            conn.execute("CREATE TABLE existing (id INTEGER)")
        with self.assertRaises(sqlite3.DatabaseError):
            await BindingDatabase(foreign).initialize()
        with closing(sqlite3.connect(foreign)) as conn:
            rows = conn.execute("SELECT name FROM sqlite_schema").fetchall()
            self.assertEqual(rows, [("existing",)])

        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        with self.assertRaises(sqlite3.DatabaseError):
            await self.database.initialize()
