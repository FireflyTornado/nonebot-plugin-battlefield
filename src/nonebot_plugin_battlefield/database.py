import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal

UserKey = tuple[str, str]
BindResult = Literal["created", "unchanged", "replaced"]
APPLICATION_ID = 0x4246544C
SCHEMA_VERSION = 1


class BindingDatabase:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize)

    def _initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            app_id = conn.execute("PRAGMA application_id").fetchone()[0]
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if app_id == APPLICATION_ID and version == SCHEMA_VERSION:
                conn.execute("SELECT adapter, user_id, eaid FROM bindings LIMIT 0")
                return
            if (
                app_id != 0
                or version != 0
                or conn.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
                ).fetchone()
            ):
                raise sqlite3.DatabaseError("绑定数据库类型或结构版本不受支持")
            conn.execute("""
                CREATE TABLE bindings (
                    adapter TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    eaid TEXT NOT NULL,
                    PRIMARY KEY (adapter, user_id)
                )
                """)
            conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    async def get(self, user: UserKey) -> str | None:
        return await asyncio.to_thread(self._get, user)

    def _get(self, user: UserKey) -> str | None:
        with closing(self._connect()) as conn:
            return self._read_eaid(conn, user)

    @staticmethod
    def _read_eaid(conn: sqlite3.Connection, user: UserKey) -> str | None:
        row = conn.execute(
            "SELECT eaid FROM bindings WHERE adapter = ? AND user_id = ?", user
        ).fetchone()
        return row[0] if row is not None else None

    async def bind(self, user: UserKey, eaid: str) -> BindResult:
        return await asyncio.to_thread(self._bind, user, eaid)

    def _bind(self, user: UserKey, eaid: str) -> BindResult:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = self._read_eaid(conn, user)
            if previous == eaid:
                return "unchanged"
            conn.execute(
                """
                INSERT INTO bindings (adapter, user_id, eaid) VALUES (?, ?, ?)
                ON CONFLICT (adapter, user_id) DO UPDATE SET eaid = excluded.eaid
                """,
                (*user, eaid),
            )
            return "created" if previous is None else "replaced"

    async def unbind(self, user: UserKey) -> bool:
        return await asyncio.to_thread(self._unbind, user)

    def _unbind(self, user: UserKey) -> bool:
        with closing(self._connect()) as conn, conn:
            deleted = conn.execute("DELETE FROM bindings WHERE adapter = ? AND user_id = ?", user)
            return deleted.rowcount == 1
