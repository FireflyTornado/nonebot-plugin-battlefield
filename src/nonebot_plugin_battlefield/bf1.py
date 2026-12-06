import asyncio
import re
import sqlite3
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from time import monotonic
from typing import Literal, cast

from nonebot import logger

from .bf1_aggregate import BF1Aggregate, SectionState, parse_aggregate
from .bf1_details import DetailKind, DetailStats, parse_details
from .bf1_servers import (
    SERVER_ENDPOINTS,
    ServerDetails,
    ServerKind,
    ServerRequest,
    ServerResult,
    ServerResults,
    parse_server_result,
    server_request,
)
from .bf1_stats import BF1Stats as BF1Stats
from .bf1_stats import parse_stats as parse_stats
from .bf1_values import MAX_INT64
from .bindings import BindingService, validate_eaid
from .config import Config
from .database import UserKey
from .gametools import Failure, GameToolsClient, GameToolsError

CACHE_SIZE = 256
MAX_IN_FLIGHT = 8
PERSONA_ID = re.compile(r"[1-9][0-9]{0,18}")
QueryKind = Literal["stats"] | DetailKind
PlayerQueryKind = Literal["all"] | QueryKind
Player = str | int
ENDPOINTS: dict[PlayerQueryKind, tuple[str, bool]] = {
    "stats": ("stats", True),
    "all": ("all", True),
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
    kind: PlayerQueryKind | ServerKind
    params: tuple[tuple[str, str], ...]


QueryResult = BF1Stats | DetailStats
Result = QueryResult | BF1Aggregate | ServerResult


@dataclass(slots=True)
class CachedResult:
    expires_at: float
    result: Result
    superseded: frozenset[QueryKind] = frozenset()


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


def _player_lookup(kind: PlayerQueryKind, params: dict[str, str]) -> Lookup:
    if ENDPOINTS[kind][1]:
        params["format_values"] = "false"
    else:
        params.pop("format_values", None)
    return Lookup("bf1", kind, tuple(sorted(params.items())))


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
        self._cache: OrderedDict[Lookup, CachedResult] = OrderedDict()
        self._in_flight: dict[Lookup, asyncio.Task[Result]] = {}
        self._closed = False

    async def stats_for(self, user: UserKey | None, eaid: Player | None = None) -> BF1Stats:
        return cast(BF1Stats, await self.query_for(user, "stats", eaid))

    async def get_stats(self, player: Player) -> BF1Stats:
        return await self.stats_for(None, player)

    async def query_for(
        self,
        user: UserKey | None,
        kind: QueryKind,
        player: Player | None = None,
        *,
        reuse_aggregate: bool = False,
    ) -> QueryResult:
        params = await self._player_params(user, player)
        key = _player_lookup(kind, params)
        return cast(QueryResult, await self._query(key, reuse_aggregate=reuse_aggregate))

    async def aggregate_for(
        self, user: UserKey | None, player: Player | None = None
    ) -> BF1Aggregate:
        params = await self._player_params(user, player)
        return cast(BF1Aggregate, await self._query(_player_lookup("all", params)))

    async def aggregate_or_stats_for(
        self, user: UserKey | None, player: Player | None = None
    ) -> BF1Aggregate | BF1Stats:
        params = await self._player_params(user, player)
        all_key = _player_lookup("all", params)
        try:
            return cast(BF1Aggregate, await self._query(all_key))
        except GameToolsError as exc:
            recoverable = (Failure.INVALID_DATA, Failure.TIMEOUT, Failure.API_UNAVAILABLE)
            if self._closed or self.client.rate_limited or exc.reason not in recoverable:
                raise
            stats_key = _player_lookup("stats", params)
            if exc.reason is Failure.INVALID_DATA:
                return cast(BF1Stats, await self._query(stats_key))
            cached = self._cached(stats_key)
            if cached is None:
                raise
            self._cache.move_to_end(stats_key)
            return cast(BF1Stats, cached.result)

    async def _player_params(self, user: UserKey | None, player: Player | None) -> dict[str, str]:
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
        return {identifier: str(player), "platform": self.platform, "lang": self.language}

    async def query_server(self, request: ServerRequest) -> ServerResult:
        kind, params = server_request(request, self.platform, self.language)
        key = Lookup("bf1", kind, tuple(sorted(params.items())))
        return cast(ServerResult, await self._query(key))

    def _cached(self, key: Lookup) -> CachedResult | None:
        cached = self._cache.get(key)
        if cached is not None and cached.expires_at <= monotonic():
            del self._cache[key]
            return None
        return cached

    def _reuse_aggregate(self, key: Lookup) -> QueryResult | None:
        all_key = _player_lookup("all", dict(key.params))
        cached = self._cached(all_key)
        kind = cast(QueryKind, key.kind)
        if cached is None or kind in cached.superseded:
            return None
        aggregate = cast(BF1Aggregate, cached.result)
        if kind == "stats":
            result: QueryResult | None = aggregate.stats
        else:
            section = aggregate.section(kind)
            if section.state not in (SectionState.AVAILABLE, SectionState.EMPTY):
                return None
            result = section.data
        self._cache.move_to_end(all_key)
        return result

    async def _query(self, key: Lookup, *, reuse_aggregate: bool = False) -> Result:
        if self._closed:
            raise GameToolsError(Failure.API_UNAVAILABLE)
        cached = self._cached(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached.result
        task = self._in_flight.get(key)
        if task is not None and task.done():
            del self._in_flight[key]
            task = None
        if task is None:
            if reuse_aggregate and (result := self._reuse_aggregate(key)) is not None:
                return result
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
            if isinstance(result, (ServerResults, ServerDetails)):
                result = replace(result, queried_at=datetime.now(UTC))
            fetched_at = monotonic()
            ttl = self.status_ttl if kind == "status" else self.server_ttl
        else:
            fetched_at = monotonic()
            ttl = self.ttl
            queried_at = datetime.now(UTC)
            platform = params["platform"]
            if kind == "all":
                result = parse_aggregate(data, platform=platform, queried_at=queried_at)
                identity_matches = (
                    result.stats.persona_id == int(params["playerid"])
                    if "playerid" in params
                    else (result.stats.player_name or "").casefold() == params["name"].casefold()
                )
                if not identity_matches:
                    logger.warning("[Battlefield] BF1 聚合响应身份与请求不一致")
                    raise GameToolsError(Failure.INVALID_DATA)
            elif kind == "stats":
                result = parse_stats(data, platform=platform, queried_at=queried_at)
            else:
                result = parse_details(kind, data, platform=platform, queried_at=queried_at)
        if ttl > 0:
            if isinstance(result, (BF1Stats, DetailStats)):
                all_key = _player_lookup("all", dict(params))
                if (previous := self._cached(all_key)) is not None:
                    # Keep the older snapshot out of the direct route even after LRU eviction.
                    previous.superseded |= {cast(QueryKind, kind)}
            self._cache[key] = CachedResult(fetched_at + ttl, result)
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
