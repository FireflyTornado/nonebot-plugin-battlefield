from dataclasses import dataclass
from typing import Literal, Protocol

from .bf1_aggregate import BF1Aggregate
from .bf1_details import DetailKind, DetailStats
from .bf1_stats import BF1Stats
from .gametools import Failure, GameToolsError

Player = str | int
QueryKind = Literal["stats"] | DetailKind
PlayerQueryKind = Literal["all"] | QueryKind
QueryResult = BF1Stats | DetailStats
PlayerResult = QueryResult | BF1Aggregate


@dataclass(frozen=True, slots=True)
class PlayerScope:
    game: str
    platform: str
    source: str


@dataclass(frozen=True, slots=True)
class PlayerIdentity:
    scope: PlayerScope
    persona_id: int
    user_id: int | None


class PlayerFetchError(GameToolsError):
    def __init__(self, reason: Failure, identity: PlayerIdentity) -> None:
        super().__init__(reason)
        self.identity = identity


@dataclass(frozen=True, slots=True)
class PlayerSnapshot:
    identity: PlayerIdentity
    result: PlayerResult
    cache_ttl_cap: float | None = None


class PlayerProvider(Protocol):
    @property
    def source(self) -> str: ...

    @property
    def rate_limited(self) -> bool: ...

    async def fetch_player(
        self, scope: PlayerScope, player: Player, kind: PlayerQueryKind, language: str
    ) -> PlayerSnapshot: ...
