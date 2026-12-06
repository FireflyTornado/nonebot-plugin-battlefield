import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

UserKey = tuple[str, str]
BindResult = Literal["created", "unchanged", "replaced"]
APPLICATION_ID = 0x4246544C
SCHEMA_VERSION = 2


class BindingDatabase:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize)

    def _initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            app_id = conn.execute("PRAGMA application_id").fetchone()[0]
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if app_id == APPLICATION_ID and version in (1, SCHEMA_VERSION):
                conn.execute("SELECT adapter, user_id, eaid FROM bindings LIMIT 0")
                if version == 1:
                    self._backup_v1()
                    self._create_identities(conn)
                    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                conn.execute(
                    "SELECT adapter, user_id, platform, persona_id FROM identities LIMIT 0"
                )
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
            self._create_identities(conn)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @staticmethod
    def _create_identities(conn: sqlite3.Connection) -> None:
        conn.execute("""
            CREATE TABLE identities (
                adapter TEXT NOT NULL,
                user_id TEXT NOT NULL,
                platform TEXT NOT NULL CHECK (platform IN ('pc', 'ps4', 'xboxone')),
                persona_id INTEGER NOT NULL CHECK (persona_id > 0),
                PRIMARY KEY (adapter, user_id, platform),
                FOREIGN KEY (adapter, user_id) REFERENCES bindings(adapter, user_id)
                    ON DELETE CASCADE
            )
            """)

    def _backup_v1(self) -> None:
        # The migration connection holds the reserved write lock. Read the old snapshot separately.
        with NamedTemporaryFile(
            dir=self.path.parent, prefix=f"{self.path.name}.v1-", suffix=".backup", delete=False
        ) as file:
            backup = Path(file.name)
        verified = False
        try:
            with closing(self._connect()) as source, closing(sqlite3.connect(backup)) as target:
                source.backup(target)
                verified = target.execute("PRAGMA quick_check").fetchall() == [
                    ("ok",)
                ] and target.execute("PRAGMA user_version").fetchone() == (1,)
                if not verified:
                    raise sqlite3.DatabaseError("绑定数据库迁移备份校验失败")
        finally:
            if not verified:
                backup.unlink(missing_ok=True)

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

    async def lookup(self, user: UserKey, platform: str) -> tuple[str, int | None] | None:
        return await asyncio.to_thread(self._lookup, user, platform)

    def _lookup(self, user: UserKey, platform: str) -> tuple[str, int | None] | None:
        with closing(self._connect()) as conn:
            return conn.execute(
                """
                SELECT b.eaid, i.persona_id FROM bindings b
                LEFT JOIN identities i ON i.adapter = b.adapter AND i.user_id = b.user_id
                    AND i.platform = ?
                WHERE b.adapter = ? AND b.user_id = ?
                """,
                (platform, *user),
            ).fetchone()

    async def remember(self, user: UserKey, eaid: str, platform: str, persona_id: int) -> None:
        await asyncio.to_thread(self._remember, user, eaid, platform, persona_id)

    def _remember(self, user: UserKey, eaid: str, platform: str, persona_id: int) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO identities(adapter, user_id, platform, persona_id)
                SELECT adapter, user_id, ?, ? FROM bindings
                WHERE adapter = ? AND user_id = ? AND eaid = ?
                ON CONFLICT(adapter, user_id, platform) DO NOTHING
                """,
                (platform, persona_id, *user, eaid),
            )

    async def bind(self, user: UserKey, eaid: str) -> BindResult:
        return await asyncio.to_thread(self._bind, user, eaid)

    def _bind(self, user: UserKey, eaid: str) -> BindResult:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = self._read_eaid(conn, user)
            if previous == eaid:
                return "unchanged"
            if previous is not None:
                conn.execute("DELETE FROM identities WHERE adapter = ? AND user_id = ?", user)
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
