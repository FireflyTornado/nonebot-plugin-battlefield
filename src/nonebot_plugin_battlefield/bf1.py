import asyncio
import re
import sqlite3
from collections import OrderedDict
from dataclasses import dataclass, fields
from functools import partial
from time import monotonic
from typing import Literal, cast

from nonebot import logger

from .bf1_details import DetailKind, DetailStats, parse_details
from .bf1_servers import (
    SERVER_ENDPOINTS,
    ServerKind,
    ServerRequest,
    ServerResult,
    parse_server_result,
    server_request,
)
from .bf1_values import (
    MAX_INT64,
    count,
    label,
    metric,
    per_minute,
    percent,
    played_seconds,
    win_ratio,
)
from .bindings import BindingService, validate_eaid
from .config import Config
from .database import UserKey
from .gametools import Failure, GameToolsClient, GameToolsError

CACHE_SIZE = 256
MAX_IN_FLIGHT = 8
PERSONA_ID = re.compile(r"[1-9][0-9]{0,18}")
QueryKind = Literal["stats"] | DetailKind
Player = str | int
ENDPOINTS: dict[QueryKind, tuple[str, bool]] = {
    "stats": ("stats", True),
    "weapons": ("weapons", True),
    "vehicles": ("vehicles", False),
    "classes": ("classes", False),
    "modes": ("gamemode", True),
}


class NoBinding(LookupError):
    pass


class InvalidPersonaID(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Lookup:
    game: str
    kind: QueryKind | ServerKind
    params: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class BF1Stats:
    player_name: str | None
    rank: int | None
    seconds_played: int | None
    kills: int | None
    deaths: int | None
    kd: float | None
    kpm: float | None
    spm: float | None
    win_percent: float | None


QueryResult = BF1Stats | DetailStats
Result = QueryResult | ServerResult


def parse_player(player: Player) -> Player:
    if isinstance(player, str):
        if not player.startswith("#"):
            return validate_eaid(player)
        digits = player[1:]
        if PERSONA_ID.fullmatch(digits) is None:
            raise InvalidPersonaID
        player = int(digits)
    if type(player) is not int or not 1 <= player <= MAX_INT64:
        raise InvalidPersonaID
    return player


def parse_stats(data: dict[str, object]) -> BF1Stats:
    seconds = played_seconds(data.get("secondsPlayed"), data.get("timePlayed"))
    kills, deaths = count(data.get("kills")), count(data.get("deaths"))
    kd = metric(data.get("killDeath"))
    if kd is None and kills is not None and deaths:
        kd = kills / deaths
    win_percent = percent(data.get("winPercent"))
    if win_percent is None:
        win_percent = win_ratio(count(data.get("wins")), count(data.get("loses")))
    stats = BF1Stats(
        player_name=label(data.get("userName")),
        rank=count(data.get("rank")),
        seconds_played=seconds,
        kills=kills,
        deaths=deaths,
        kd=kd,
        kpm=per_minute(metric(data.get("killsPerMinute")), kills, seconds),
        spm=metric(data.get("scorePerMinute")),
        win_percent=win_percent,
    )
    missing = {field.name for field in fields(stats) if getattr(stats, field.name) is None}
    if len(missing - {"player_name"}) == len(fields(stats)) - 1:
        logger.warning("[Battlefield] BF1 数据解析失败，响应没有可用的战绩字段")
        raise GameToolsError(Failure.INVALID_DATA)
    if missing:
        logger.debug("[Battlefield] BF1 响应缺少可用字段 {}", ", ".join(sorted(missing)))
    return stats


class BF1Service:
    def __init__(
        self, client: GameToolsClient, bindings: BindingService | None, config: Config
    ) -> None:
        self.client = client
        self.bindings = bindings
        self.platform = config.battlefield_default_platform
        self.language = config.battlefield_default_language
        self.ttl = config.battlefield_cache_ttl
        self.server_ttl = config.battlefield_server_cache_ttl
        self.status_ttl = config.battlefield_status_cache_ttl
        self._cache: OrderedDict[Lookup, tuple[float, Result]] = OrderedDict()
        self._in_flight: dict[Lookup, asyncio.Task[Result]] = {}
        self._closed = False

    async def stats_for(self, user: UserKey | None, eaid: Player | None = None) -> BF1Stats:
        return cast(BF1Stats, await self.query_for(user, "stats", eaid))

    async def get_stats(self, player: Player) -> BF1Stats:
        return await self.stats_for(None, player)

    async def query_for(
        self, user: UserKey | None, kind: QueryKind, player: Player | None = None
    ) -> QueryResult:
        if player is None:
            if user is None:
                raise NoBinding
            if self.bindings is None:
                raise sqlite3.OperationalError("Battlefield bindings unavailable")
            player = await self.bindings.get(user)
            if player is None:
                raise NoBinding
        player = parse_player(player)
        identifier = "playerid" if isinstance(player, int) else "name"
        params = {identifier: str(player), "platform": self.platform, "lang": self.language}
        if ENDPOINTS[kind][1]:
            params["format_values"] = "false"
        key = Lookup("bf1", kind, tuple(sorted(params.items())))
        return cast(QueryResult, await self._query(key))

    async def query_server(self, request: ServerRequest) -> ServerResult:
        kind, params = server_request(request, self.platform, self.language)
        key = Lookup("bf1", kind, tuple(sorted(params.items())))
        return cast(ServerResult, await self._query(key))

    async def _query(self, key: Lookup) -> Result:
        if self._closed:
            raise GameToolsError(Failure.API_UNAVAILABLE)
        cached = self._cache.get(key)
        if cached is not None:
            if cached[0] > monotonic():
                self._cache.move_to_end(key)
                return cached[1]
            del self._cache[key]
        task = self._in_flight.get(key)
        if task is not None and task.done():
            del self._in_flight[key]
            task = None
        if task is None:
            if len(self._in_flight) >= MAX_IN_FLIGHT:
                raise GameToolsError(Failure.BUSY)
            task = asyncio.create_task(self._fetch(key))
            self._in_flight[key] = task
            task.add_done_callback(partial(self._complete, key))
        return await asyncio.shield(task)

    def _complete(self, key: Lookup, task: asyncio.Task[Result]) -> None:
        if self._in_flight.get(key) is task:
            del self._in_flight[key]
        if not task.cancelled():
            task.exception()

    async def _fetch(self, key: Lookup) -> Result:
        kind = key.kind
        params = dict(key.params)
        endpoint = SERVER_ENDPOINTS[kind] if kind in SERVER_ENDPOINTS else ENDPOINTS[kind][0]
        data = await self.client.get_json(f"{key.game}/{endpoint}/", params)
        result: Result
        if kind in ("servers", "server", "status"):
            result = parse_server_result(kind, data, params)
            ttl = self.status_ttl if kind == "status" else self.server_ttl
        else:
            result = parse_stats(data) if kind == "stats" else parse_details(kind, data)
            ttl = self.ttl
        if ttl > 0:
            self._cache[key] = (monotonic() + ttl, result)
            if len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return result

    async def aclose(self) -> None:
        self._closed = True
        tasks = list(self._in_flight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._cache.clear()
        await self.client.aclose()
