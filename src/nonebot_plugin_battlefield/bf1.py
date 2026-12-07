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
from .bf1_details import (
    DetailKind,
    DetailStats,
    equipment_identity,
    equipment_matches,
    parse_details,
)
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
from .bf1_values import MAX_INT64, asset_url, label, positive_id
from .bindings import BindingService, validate_eaid
from .config import Config
from .database import UserKey
from .gametools import Failure, GameToolsClient, GameToolsError
from .names import HAN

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
        self._names: OrderedDict[tuple[str, str], tuple[float, int]] = OrderedDict()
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
        params, binding = await self._player_params(user, player)
        key = _player_lookup(kind, params)
        result = cast(QueryResult, await self._query(key, reuse_aggregate=reuse_aggregate))
        await self._remember_binding(binding, result.persona_id, params["platform"])
        return result

    async def aggregate_for(
        self, user: UserKey | None, player: Player | None = None
    ) -> BF1Aggregate:
        params, binding = await self._player_params(user, player)
        result = cast(BF1Aggregate, await self._query(_player_lookup("all", params)))
        await self._remember_binding(binding, result.stats.persona_id, params["platform"])
        return result

    async def equipment_by_name(self, result: DetailStats, name: str) -> tuple[DetailStats, str]:
        if (
            result.kind not in ("weapons", "vehicles")
            or result.persona_id is None
            or result.platform is None
            or self.language.casefold() == "en-us"
            or HAN.search(name)
            or re.search(r"[a-zA-Z]", name) is None
            or not any(HAN.search(entry.name) for entry in result.entries)
            or equipment_matches(result.entries, name)
        ):
            return result, name
        # An English lookup uses an independently verified snapshot of the same persona.
        key = _player_lookup(
            result.kind,
            {
                "playerid": str(result.persona_id),
                "platform": result.platform,
                "lang": "en-us",
            },
        )
        try:
            english = cast(DetailStats, await self._query(key, reuse_aggregate=True))
        except GameToolsError as exc:
            if exc.reason is Failure.NOT_FOUND:
                return result, name
            raise
        if (
            result.user_id is not None
            and english.user_id is not None
            and result.user_id != english.user_id
        ):
            raise GameToolsError(Failure.IDENTITY_MISMATCH)
        matches = equipment_matches(english.entries, name)
        if not matches:
            return result, name
        if len(matches) == 1 and (identity := equipment_identity(matches[0])) is not None:
            using_asset = identity[0] == "asset"
            peers = sum(
                equipment_identity(row, asset=using_asset) == identity for row in english.entries
            )
            localized = tuple(
                row
                for row in result.entries
                if equipment_identity(row, asset=using_asset) == identity
            )
            if peers == len(localized) == 1:
                return replace(result, entries=localized), localized[0].name
        # Shared artwork cannot identify a variant. Keep the English snapshot intact.
        return english, name

    async def aggregate_or_stats_for(
        self, user: UserKey | None, player: Player | None = None
    ) -> BF1Aggregate | BF1Stats:
        params, binding = await self._player_params(user, player)
        all_key = _player_lookup("all", params)
        try:
            result = cast(BF1Aggregate, await self._query(all_key))
        except GameToolsError as exc:
            recoverable = (Failure.INVALID_DATA, Failure.TIMEOUT, Failure.API_UNAVAILABLE)
            if self._closed or self.client.rate_limited or exc.reason not in recoverable:
                raise
            stats_key = _player_lookup("stats", params)
            if exc.reason is Failure.INVALID_DATA:
                stats = cast(BF1Stats, await self._query(stats_key))
            else:
                cached = self._cached(stats_key)
                if cached is None:
                    raise
                self._cache.move_to_end(stats_key)
                stats = cast(BF1Stats, cached.result)
            await self._remember_binding(binding, stats.persona_id, params["platform"])
            return stats
        await self._remember_binding(binding, result.stats.persona_id, params["platform"])
        return result

    async def _player_params(
        self, user: UserKey | None, player: Player | None
    ) -> tuple[dict[str, str], tuple[UserKey, str] | None]:
        platform = self.platform
        binding = None
        if player is None:
            if user is None:
                raise NoBinding
            if self.bindings is None:
                raise sqlite3.OperationalError("Battlefield bindings unavailable")
            row = await self.bindings.lookup(user, platform)
            if row is None:
                raise NoBinding
            eaid, persona_id = row
            player = persona_id if persona_id is not None else eaid
            if persona_id is None:
                binding = (user, eaid)
        player = parse_player(player)
        if isinstance(player, str):
            name_key = (platform, player.casefold())
            if (known := self._names.get(name_key)) is not None:
                expires, persona_id = known
                if expires > monotonic():
                    self._names.move_to_end(name_key)
                    player = persona_id
                else:
                    del self._names[name_key]
        identifier = "playerid" if isinstance(player, int) else "name"
        return {identifier: str(player), "platform": platform, "lang": self.language}, binding

    async def _remember_binding(
        self, binding: tuple[UserKey, str] | None, persona_id: int | None, platform: str
    ) -> None:
        if binding is not None and persona_id is not None and self.bindings is not None:
            user, eaid = binding
            try:
                await self.bindings.remember(user, eaid, platform, persona_id)
            except sqlite3.Error as exc:
                logger.warning("[Battlefield] 无法保存已验证的绑定身份（{}）", type(exc).__name__)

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
        path = f"{key.game}/{endpoint}/"
        result: Result
        if kind in ("servers", "server", "status"):
            data = await self.client.get_json(path, params)
            result = parse_server_result(kind, data, params)
            if isinstance(result, (ServerResults, ServerDetails)):
                result = replace(result, queried_at=datetime.now(UTC))
            fetched_at = monotonic()
            ttl = self.status_ttl if kind == "status" else self.server_ttl
        else:
            data = await self._verified_player_data(path, params)
            fetched_at = monotonic()
            ttl = self.ttl
            queried_at = datetime.now(UTC)
            platform = params["platform"]
            if kind == "all":
                result = parse_aggregate(data, platform=platform, queried_at=queried_at)
            elif kind == "stats":
                result = parse_stats(data, platform=platform, queried_at=queried_at)
            else:
                result = parse_details(kind, data, platform=platform, queried_at=queried_at)
            identity = result.stats if isinstance(result, BF1Aggregate) else result
            if ttl > 0 and identity.persona_id is not None:
                if name := params.pop("name", None):
                    self._cache_name(platform, name, identity.persona_id, fetched_at + ttl)
                params["playerid"] = str(identity.persona_id)
                key = _player_lookup(kind, params)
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

    def _cache_name(self, platform: str, name: str, persona_id: int, expires: float) -> None:
        key = (platform, name.casefold())
        self._names[key] = (expires, persona_id)
        self._names.move_to_end(key)
        if len(self._names) > CACHE_SIZE:
            self._names.popitem(last=False)

    @staticmethod
    def _verify_persona(data: dict[str, object], platform: str, persona_id: int) -> None:
        reported_platform = data.get("platform")
        if positive_id(data.get("id")) != persona_id or (
            reported_platform is not None
            and (not isinstance(reported_platform, str) or reported_platform.lower() != platform)
        ):
            logger.warning("[Battlefield] BF1 响应 Persona ID 或平台与请求不一致")
            raise GameToolsError(Failure.IDENTITY_MISMATCH)

    async def _verified_player_data(self, path: str, params: dict[str, str]) -> dict[str, object]:
        platform = params["platform"]
        if "playerid" in params:
            data = await self.client.get_json(path, params)
            self._verify_persona(data, platform, int(params["playerid"]))
            return data
        name = params["name"]
        data = None
        try:
            data = await self.client.get_json(path, params)
        except GameToolsError as exc:
            if exc.reason is not Failure.NOT_FOUND:
                raise
        if data is not None and (label(data.get("userName")) or "").casefold() == name.casefold():
            if (persona_id := positive_id(data.get("id"))) is not None:
                self._verify_persona(data, platform, persona_id)
                return data
        try:
            identity = await self.client.get_json(
                "bf1/player/", {"name": name, "platform": platform, "skip_battlelog": "true"}
            )
        except GameToolsError as exc:
            if data is not None and exc.reason is Failure.NOT_FOUND:
                raise GameToolsError(Failure.IDENTITY_MISMATCH) from None
            raise
        persona_id = positive_id(identity.get("id"))
        if (
            persona_id is None
            or (label(identity.get("userName")) or "").casefold() != name.casefold()
        ):
            raise GameToolsError(Failure.IDENTITY_MISMATCH)
        self._verify_persona(identity, platform, persona_id)
        if data is None or positive_id(data.get("id")) != persona_id:
            by_id = {k: v for k, v in params.items() if k != "name"}
            data = await self.client.get_json(path, by_id | {"playerid": str(persona_id)})
        self._verify_persona(data, platform, persona_id)
        expected_user = positive_id(identity.get("userId"))
        actual_user = positive_id(data.get("userId"))
        if expected_user is not None and actual_user is not None and actual_user != expected_user:
            raise GameToolsError(Failure.IDENTITY_MISMATCH)
        if actual_user is None and expected_user is not None:
            data = data | {"userId": expected_user}
        if not asset_url(data.get("avatar")) and (avatar := asset_url(identity.get("avatar"))):
            data = data | {"avatar": avatar}
        return data

    async def aclose(self) -> None:
        self._closed = True
        tasks = list(self._in_flight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._cache.clear()
        self._names.clear()
        await self.client.aclose()
