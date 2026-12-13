import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from nonebot_plugin_battlefield.bindings import BindingService, InvalidEAID
from nonebot_plugin_battlefield.database import (
    APPLICATION_ID,
    SCHEMA_VERSION,
    BindingDatabase,
    VerifiedBinding,
)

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

    async def test_v2_extension_backs_up_once_and_allows_legacy_reads_and_writes(self) -> None:
        await self.bindings.bind(USER, "SavedPlayer")
        await self.bindings.remember(USER, "SavedPlayer", "ps4", 44)
        await self.database.initialize(verified_bindings=True)
        await self.database.initialize(verified_bindings=True)
        backups = list(self.path.parent.glob(f"{self.path.name}.v2-*.backup"))
        self.assertEqual(len(backups), 1)
        with closing(sqlite3.connect(backups[0])) as backup:
            self.assertEqual(backup.execute("PRAGMA quick_check").fetchall(), [("ok",)])
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone(), (2,))
            self.assertEqual(
                backup.execute("SELECT eaid FROM bindings").fetchall(), [("SavedPlayer",)]
            )
            self.assertIsNone(
                backup.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name = 'bf_manager_bindings'"
                ).fetchone()
            )
        state = await self.bindings.lookup_verified(USER)
        await self.bindings.remember_verified(
            USER, state, VerifiedBinding(45, "SavedPlayer", 100, None)
        )
        legacy = BindingService(BindingDatabase(self.path))
        await legacy.database.initialize()
        self.assertEqual(await legacy.lookup(USER, "ps4"), ("SavedPlayer", 44))
        self.assertEqual(await legacy.lookup(USER, "pc"), ("SavedPlayer", None))
        self.assertEqual(await legacy.bind(USER, "ChangedPlayer"), "replaced")
        self.assertEqual(await legacy.bind(USER, "SavedPlayer"), "replaced")
        self.assertIsNone((await self.bindings.lookup_verified(USER)).verified)
        await self.bindings.remember_verified(
            USER, state, VerifiedBinding(45, "SavedPlayer", 100, None)
        )
        self.assertIsNone((await self.bindings.lookup_verified(USER)).verified)
        await legacy.unbind(USER)
        await legacy.bind(USER, "SavedPlayer")
        self.assertNotEqual((await self.bindings.lookup_verified(USER)).revision, state.revision)

    async def test_v2_extension_rolls_back_on_failed_validation(self) -> None:
        await self.bindings.bind(USER, "KeptPlayer")

        class FailingDatabase(BindingDatabase):
            @staticmethod
            def _check_extension(conn):
                raise sqlite3.DatabaseError("fixture validation failure")

        with self.assertRaises(sqlite3.DatabaseError):
            await FailingDatabase(self.path).initialize(verified_bindings=True)
        self.assertEqual(await self.bindings.get(USER), "KeptPlayer")
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (2,))
            self.assertIsNone(
                conn.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name = 'bf_manager_bindings'"
                ).fetchone()
            )
        await self.database.initialize(verified_bindings=True)
        self.assertEqual((await self.bindings.lookup_verified(USER)).eaid, "KeptPlayer")

    async def test_persistent_pc_evidence_cannot_overwrite_conflicting_binding(self) -> None:
        await self.database.initialize(verified_bindings=True)
        await self.bindings.bind(USER, "SavedPlayer")
        state = await self.bindings.lookup_verified(USER)
        await self.bindings.remember_verified(
            USER, state, VerifiedBinding(2, "SavedPlayer", 100, None)
        )
        await self.bindings.remember_verified(
            USER, state, VerifiedBinding(3, "SavedPlayer", 101, None)
        )
        await self.bindings.remember(USER, "SavedPlayer", "pc", 3, revision=state.revision)
        self.assertEqual((await self.bindings.lookup_verified(USER)).verified.persona_id, 2)
        self.assertIsNone((await self.bindings.lookup_verified(USER)).legacy_pid)
        other = ("OneBot V11", "10002")
        await self.bindings.bind(other, "SavedPlayer")
        await self.bindings.remember(other, "SavedPlayer", "pc", 4)
        state = await self.bindings.lookup_verified(other)
        await self.bindings.remember_verified(
            other, state, VerifiedBinding(2, "SavedPlayer", 101, None)
        )
        self.assertIsNone((await self.bindings.lookup_verified(other)).verified)
