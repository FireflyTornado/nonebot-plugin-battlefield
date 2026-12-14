import asyncio
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

UserKey = tuple[str, str]
BindResult = Literal["created", "unchanged", "replaced"]
APPLICATION_ID = 0x4246544C
SCHEMA_VERSION = 2


@dataclass(frozen=True, slots=True)
class VerifiedBinding:
    persona_id: int
    display_name: str
    verified_at: float
    expires_at: float | None
    game: str = "bf1"
    platform: str = "pc"
    source: str = "bf-manager"


@dataclass(frozen=True, slots=True)
class BindingState:
    eaid: str
    legacy_pid: int | None
    revision: bytes
    verified: VerifiedBinding | None


class BindingDatabase:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    async def initialize(self, *, verified_bindings: bool = False) -> None:
        await asyncio.to_thread(self._initialize, verified_bindings)

    def _initialize(self, verified_bindings: bool) -> None:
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
                if verified_bindings:
                    self._extend_v2(conn, backup=version == SCHEMA_VERSION)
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
            if verified_bindings:
                self._extend_v2(conn, backup=False)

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

    def _extend_v2(self, conn: sqlite3.Connection, *, backup: bool) -> None:
        existing = conn.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'bf_manager_bindings'"
        ).fetchone()
        if existing is not None:
            conn.execute(
                "SELECT revision, game, platform, source, persona_id, display_name, verified_at,"
                " expires_at FROM bf_manager_bindings LIMIT 0"
            )
            self._check_extension(conn)
            return
        if backup:
            self._backup(SCHEMA_VERSION)
        conn.execute("""
            CREATE TABLE bf_manager_bindings (
                adapter TEXT NOT NULL,
                user_id TEXT NOT NULL,
                revision BLOB NOT NULL DEFAULT (randomblob(16)),
                game TEXT NOT NULL DEFAULT 'bf1' CHECK (game = 'bf1'),
                platform TEXT NOT NULL DEFAULT 'pc' CHECK (platform = 'pc'),
                source TEXT NOT NULL DEFAULT 'bf-manager' CHECK (source = 'bf-manager'),
                persona_id INTEGER CHECK (persona_id > 0),
                display_name TEXT,
                verified_at REAL,
                expires_at REAL,
                CHECK (persona_id IS NULL OR (display_name IS NOT NULL AND verified_at IS NOT NULL)),
                PRIMARY KEY (adapter, user_id),
                FOREIGN KEY (adapter, user_id) REFERENCES bindings(adapter, user_id) ON DELETE CASCADE
            )
            """)
        conn.execute("""
            INSERT INTO bf_manager_bindings(adapter, user_id) SELECT adapter, user_id FROM bindings
            """)
        conn.execute("""
            CREATE TRIGGER bf_manager_binding_insert AFTER INSERT ON bindings
            BEGIN
                INSERT INTO bf_manager_bindings(adapter, user_id) VALUES (NEW.adapter, NEW.user_id);
            END
            """)
        conn.execute("""
            CREATE TRIGGER bf_manager_binding_replace AFTER UPDATE OF eaid ON bindings
            WHEN OLD.eaid <> NEW.eaid
            BEGIN
                DELETE FROM bf_manager_bindings WHERE adapter = OLD.adapter AND user_id = OLD.user_id;
                INSERT INTO bf_manager_bindings(adapter, user_id) VALUES (NEW.adapter, NEW.user_id);
            END
            """)
        self._check_extension(conn)

    @staticmethod
    def _check_extension(conn: sqlite3.Connection) -> None:
        if (
            conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]
            or conn.execute("PRAGMA foreign_key_check(bf_manager_bindings)").fetchone() is not None
            or conn.execute("""
                SELECT COUNT(*) FROM sqlite_schema
                WHERE type = 'trigger' AND tbl_name = 'bindings'
                    AND name IN ('bf_manager_binding_insert', 'bf_manager_binding_replace')
                """).fetchone()
            != (2,)
            or conn.execute("""
                SELECT 1 FROM bindings b LEFT JOIN bf_manager_bindings e USING (adapter, user_id)
                WHERE e.revision IS NULL LIMIT 1
                """).fetchone()
            is not None
        ):
            raise sqlite3.DatabaseError("绑定证据扩展校验失败")

    def _backup_v1(self) -> None:
        self._backup(1)

    def _backup(self, version: int) -> None:
        # The migration connection holds the reserved write lock. Read the old snapshot separately.
        with NamedTemporaryFile(
            dir=self.path.parent,
            prefix=f"{self.path.name}.v{version}-",
            suffix=".backup",
            delete=False,
        ) as file:
            backup = Path(file.name)
        verified = False
        try:
            with closing(self._connect()) as source, closing(sqlite3.connect(backup)) as target:
                source.backup(target)
                verified = target.execute("PRAGMA quick_check").fetchall() == [
                    ("ok",)
                ] and target.execute("PRAGMA user_version").fetchone() == (version,)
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

    async def lookup_verified(self, user: UserKey) -> BindingState | None:
        return await asyncio.to_thread(self._lookup_verified, user)

    def _lookup_verified(self, user: UserKey) -> BindingState | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT b.eaid, i.persona_id, e.revision, e.persona_id, e.display_name,
                    e.verified_at, e.expires_at, e.game, e.platform, e.source
                FROM bindings b
                JOIN bf_manager_bindings e USING (adapter, user_id)
                LEFT JOIN identities i ON i.adapter = b.adapter AND i.user_id = b.user_id
                    AND i.platform = e.platform
                WHERE b.adapter = ? AND b.user_id = ?
                """,
                user,
            ).fetchone()
        if row is None:
            return None
        eaid, legacy_pid, revision, *proof = row
        return BindingState(
            eaid, legacy_pid, revision, VerifiedBinding(*proof) if proof[0] is not None else None
        )

    async def remember_verified(
        self, user: UserKey, binding: BindingState, proof: VerifiedBinding
    ) -> None:
        await asyncio.to_thread(self._remember_verified, user, binding, proof)

    def _remember_verified(
        self, user: UserKey, binding: BindingState, proof: VerifiedBinding
    ) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE bf_manager_bindings AS e
                SET persona_id = ?, display_name = ?, verified_at = ?, expires_at = ?
                WHERE adapter = ? AND user_id = ? AND revision = ?
                    AND game = ? AND platform = ? AND source = ?
                    AND (persona_id IS NULL OR
                        (persona_id = ? AND verified_at < ? AND expires_at IS NOT NULL))
                    AND EXISTS (
                        SELECT 1 FROM bindings b
                        WHERE b.adapter = e.adapter AND b.user_id = e.user_id AND b.eaid = ?
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM identities i WHERE i.adapter = e.adapter AND i.user_id = e.user_id
                            AND i.platform = e.platform AND i.persona_id <> ?
                    )
                """,
                (
                    proof.persona_id,
                    proof.display_name,
                    proof.verified_at,
                    proof.expires_at,
                    *user,
                    binding.revision,
                    proof.game,
                    proof.platform,
                    proof.source,
                    proof.persona_id,
                    proof.verified_at,
                    binding.eaid,
                    proof.persona_id,
                ),
            )

    async def remember(
        self,
        user: UserKey,
        eaid: str,
        platform: str,
        persona_id: int,
        *,
        revision: bytes | None = None,
    ) -> None:
        await asyncio.to_thread(self._remember, user, eaid, platform, persona_id, revision)

    def _remember(
        self,
        user: UserKey,
        eaid: str,
        platform: str,
        persona_id: int,
        revision: bytes | None,
    ) -> None:
        with closing(self._connect()) as conn, conn:
            if revision is not None:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT revision, persona_id FROM bf_manager_bindings"
                    " WHERE adapter = ? AND user_id = ?",
                    user,
                ).fetchone()
                if row is None or row[0] != revision or row[1] not in (None, persona_id):
                    return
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
