import asyncio
import re
import sqlite3
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from time import monotonic
from typing import cast

from nonebot import logger

from .bf1_aggregate import BF1Aggregate, SectionState
from .bf1_bf_manager import BF_MANAGER_SOURCE, SUPPORTED_VIEWS, BFManagerPlayerProvider
from .bf1_details import DetailStats, equipment_identity, equipment_matches
from .bf1_gametools import GAMETOOLS_SOURCE, GameToolsPlayerProvider
from .bf1_provider import (
    Player,
    PlayerIdentity,
    PlayerProvider,
    PlayerQueryKind,
    PlayerScope,
    QueryKind,
    QueryResult,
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
from .bf1_values import MAX_INT64, positive_id
from .bf_manager import BFManagerClient
from .bindings import BindingService, validate_eaid
from .config import Config
from .database import UserKey
from .gametools import Failure, GameToolsClient, GameToolsError
from .names import HAN

CACHE_SIZE = 256
MAX_IN_FLIGHT = 8
PERSONA_ID = re.compile(r"[1-9][0-9]{0,18}")


class NoBinding(LookupError):
    pass


class InvalidPersonaID(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ServerLookup:
    game: str
    kind: ServerKind
    params: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class PlayerLookup:
    scope: PlayerScope
    kind: PlayerQueryKind
    player: Player
    language: str


Lookup = PlayerLookup | ServerLookup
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


def _check_account(actual: int | None, expected: int | None) -> None:
    if actual is not None and expected is not None and actual != expected:
        raise GameToolsError(Failure.IDENTITY_MISMATCH)


def _check_result_account(result: Result, expected: int | None) -> Result:
    if isinstance(result, BF1Aggregate):
        _check_account(result.stats.user_id, expected)
    elif isinstance(result, (BF1Stats, DetailStats)):
        _check_account(result.user_id, expected)
    return result


class BF1Service:
    def __init__(
        self,
        client: GameToolsClient,
        bindings: BindingService | None,
        config: Config,
        *,
        player_provider: PlayerProvider | None = None,
        shadow_provider: BFManagerPlayerProvider | None = None,
    ) -> None:
        self.client = client
        self._player_provider = (
            GameToolsPlayerProvider(client) if player_provider is None else player_provider
        )
        self._shadow_provider = None
        if config.battlefield_bf_manager_enabled:
            try:
                self._shadow_provider = (
                    shadow_provider
                    if shadow_provider is not None
                    else BFManagerPlayerProvider(BFManagerClient(config))
                )
            except ValueError:
                logger.warning("[Battlefield] bf-manager 影子查询配置无效")
        self.bindings = bindings
        self.platform = config.battlefield_default_platform
        self.language = config.battlefield_default_language
        self.ttl = config.battlefield_cache_ttl
        self.server_ttl = config.battlefield_server_cache_ttl
        self.status_ttl = config.battlefield_status_cache_ttl
        self._shadow_ttl = config.battlefield_bf_manager_cache_ttl
        self._cache: OrderedDict[Lookup, CachedResult] = OrderedDict()
        self._names: OrderedDict[tuple[PlayerScope, str], tuple[float, PlayerIdentity]] = (
            OrderedDict()
        )
        self._shadow_cache: OrderedDict[Lookup, CachedResult] = OrderedDict()
        self._shadow_names: OrderedDict[tuple[PlayerScope, str], tuple[float, PlayerIdentity]] = (
            OrderedDict()
        )
        self._in_flight: dict[Lookup, asyncio.Task[Result]] = {}
        self._closed = False

    async def stats_for(self, user: UserKey | None, eaid: Player | None = None) -> BF1Stats:
        return cast(BF1Stats, await self.query_for(user, "stats", eaid))

    async def get_stats(self, player: Player) -> BF1Stats:
        return await self.stats_for(None, player)

    async def shadow_query(self, player: Player, kind: QueryKind) -> QueryResult:
        """Run an explicit, read-only bf-manager query outside the command handlers."""
        if self._closed or self._shadow_provider is None:
            raise GameToolsError(Failure.API_UNAVAILABLE)
        if self.platform != "pc" or kind not in SUPPORTED_VIEWS:
            raise GameToolsError(Failure.UNSUPPORTED)
        scope = PlayerScope("bf1", self.platform, BF_MANAGER_SOURCE)
        key, expected = self._scoped_lookup(scope, kind, parse_player(player), self.language)
        return cast(QueryResult, await self._query(key, expected_user_id=expected))

    async def query_for(
        self,
        user: UserKey | None,
        kind: QueryKind,
        player: Player | None = None,
        *,
        reuse_aggregate: bool = False,
    ) -> QueryResult:
        key, binding, expected_user_id = await self._player_lookup(kind, user, player)
        result = cast(
            QueryResult,
            await self._query(
                key, reuse_aggregate=reuse_aggregate, expected_user_id=expected_user_id
            ),
        )
        await self._remember_binding(binding, result.persona_id, key.scope)
        return result

    async def aggregate_for(
        self, user: UserKey | None, player: Player | None = None
    ) -> BF1Aggregate:
        key, binding, expected_user_id = await self._player_lookup("all", user, player)
        result = cast(BF1Aggregate, await self._query(key, expected_user_id=expected_user_id))
        await self._remember_binding(binding, result.stats.persona_id, key.scope)
        return result

    async def equipment_by_name(self, result: DetailStats, name: str) -> tuple[DetailStats, str]:
        if (
            result.kind not in ("weapons", "vehicles")
            or result.source == BF_MANAGER_SOURCE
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
        key = PlayerLookup(
            PlayerScope("bf1", result.platform, self._player_provider.source),
            result.kind,
            result.persona_id,
            "en-us",
        )
        try:
            english = cast(
                DetailStats,
                await self._query(key, reuse_aggregate=True, expected_user_id=result.user_id),
            )
        except GameToolsError as exc:
            if exc.reason is Failure.NOT_FOUND:
                return result, name
            raise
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
        all_key, binding, expected_user_id = await self._player_lookup("all", user, player)
        try:
            result = cast(
                BF1Aggregate, await self._query(all_key, expected_user_id=expected_user_id)
            )
        except GameToolsError as exc:
            recoverable = (Failure.INVALID_DATA, Failure.TIMEOUT, Failure.API_UNAVAILABLE)
            if self._closed or self._player_provider.rate_limited or exc.reason not in recoverable:
                raise
            stats_key = replace(all_key, kind="stats")
            if exc.reason is Failure.INVALID_DATA:
                stats = cast(
                    BF1Stats, await self._query(stats_key, expected_user_id=expected_user_id)
                )
            else:
                cached = self._cached(stats_key)
                if cached is None:
                    raise
                self._cache.move_to_end(stats_key)
                stats = cast(BF1Stats, _check_result_account(cached.result, expected_user_id))
            await self._remember_binding(binding, stats.persona_id, all_key.scope)
            return stats
        await self._remember_binding(binding, result.stats.persona_id, all_key.scope)
        return result

    async def _player_lookup(
        self, kind: PlayerQueryKind, user: UserKey | None, player: Player | None
    ) -> tuple[PlayerLookup, tuple[UserKey, str] | None, int | None]:
        scope = PlayerScope("bf1", self.platform, self._player_provider.source)
        binding = None
        if player is None:
            if user is None:
                raise NoBinding
            if self.bindings is None:
                raise sqlite3.OperationalError("Battlefield bindings unavailable")
            row = await self.bindings.lookup(user, scope.platform)
            if row is None:
                raise NoBinding
            eaid, persona_id = row
            # SQLite v2 anchors belong to the original GameTools identity scope.
            if scope.source != GAMETOOLS_SOURCE:
                persona_id = None
            player = persona_id if persona_id is not None else eaid
            if persona_id is None and scope.source == GAMETOOLS_SOURCE:
                binding = (user, eaid)
        key, expected_user_id = self._scoped_lookup(
            scope, kind, parse_player(player), self.language
        )
        return key, binding, expected_user_id

    def _scoped_lookup(
        self, scope: PlayerScope, kind: PlayerQueryKind, player: Player, language: str
    ) -> tuple[PlayerLookup, int | None]:
        expected_user_id = None
        if isinstance(player, str):
            names = self._names_for(scope)
            name_key = (scope, player.casefold())
            if (known := names.get(name_key)) is not None:
                expires, identity = known
                if expires > monotonic():
                    names.move_to_end(name_key)
                    player = identity.persona_id
                    expected_user_id = identity.user_id
                else:
                    del names[name_key]
        return PlayerLookup(scope, kind, player, language), expected_user_id

    def _names_for(
        self, scope: PlayerScope
    ) -> OrderedDict[tuple[PlayerScope, str], tuple[float, PlayerIdentity]]:
        return self._shadow_names if scope.source == BF_MANAGER_SOURCE else self._names

    async def _remember_binding(
        self, binding: tuple[UserKey, str] | None, persona_id: int | None, scope: PlayerScope
    ) -> None:
        if binding is not None and persona_id is not None and self.bindings is not None:
            user, eaid = binding
            try:
                await self.bindings.remember(user, eaid, scope.platform, persona_id)
            except sqlite3.Error as exc:
                logger.warning("[Battlefield] 无法保存已验证的绑定身份（{}）", type(exc).__name__)

    async def query_server(self, request: ServerRequest) -> ServerResult:
        kind, params = server_request(request, self.platform, self.language)
        key = ServerLookup("bf1", kind, tuple(sorted(params.items())))
        return cast(ServerResult, await self._query(key))

    def _cache_for(self, key: Lookup) -> OrderedDict[Lookup, CachedResult]:
        if isinstance(key, PlayerLookup) and key.scope.source == BF_MANAGER_SOURCE:
            return self._shadow_cache
        return self._cache

    def _cached(self, key: Lookup) -> CachedResult | None:
        cache = self._cache_for(key)
        cached = cache.get(key)
        if cached is not None and cached.expires_at <= monotonic():
            del cache[key]
            return None
        return cached

    def _reuse_aggregate(self, key: PlayerLookup) -> QueryResult | None:
        all_key = replace(key, kind="all")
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
        self._cache_for(all_key).move_to_end(all_key)
        return result

    async def _query(
        self, key: Lookup, *, reuse_aggregate: bool = False, expected_user_id: int | None = None
    ) -> Result:
        if self._closed:
            raise GameToolsError(Failure.API_UNAVAILABLE)
        cached = self._cached(key)
        if cached is not None:
            self._cache_for(key).move_to_end(key)
            return _check_result_account(cached.result, expected_user_id)
        task = self._in_flight.get(key)
        if task is not None and task.done():
            del self._in_flight[key]
            task = None
        if task is None:
            if reuse_aggregate and isinstance(key, PlayerLookup):
                if (result := self._reuse_aggregate(key)) is not None:
                    return _check_result_account(result, expected_user_id)
            if (
                isinstance(key, PlayerLookup)
                and key.scope.source == BF_MANAGER_SOURCE
                and self._shadow_provider is not None
                and self._shadow_provider.rate_limited
            ):
                raise GameToolsError(Failure.RATE_LIMITED)
            if len(self._in_flight) >= MAX_IN_FLIGHT:
                raise GameToolsError(Failure.BUSY)
            task = asyncio.create_task(self._fetch(key, expected_user_id))
            self._in_flight[key] = task
            task.add_done_callback(partial(self._complete, key))
        return _check_result_account(await asyncio.shield(task), expected_user_id)

    def _complete(self, key: Lookup, task: asyncio.Task[Result]) -> None:
        if self._in_flight.get(key) is task:
            del self._in_flight[key]
        if not task.cancelled():
            task.exception()

    async def _fetch(self, key: Lookup, expected_user_id: int | None) -> Result:
        result: Result
        if isinstance(key, ServerLookup):
            path = f"{key.game}/{SERVER_ENDPOINTS[key.kind]}/"
            params = dict(key.params)
            data = await self.client.get_json(path, params)
            result = parse_server_result(key.kind, data, params)
            if isinstance(result, (ServerResults, ServerDetails)):
                result = replace(result, queried_at=datetime.now(UTC))
            fetched_at = monotonic()
            ttl = self.status_ttl if key.kind == "status" else self.server_ttl
        else:
            provider = self._player_provider
            ttl = self.ttl
            if key.scope.source == BF_MANAGER_SOURCE:
                if self._shadow_provider is None:
                    raise GameToolsError(Failure.API_UNAVAILABLE)
                provider = self._shadow_provider
                ttl = self._shadow_ttl
            snapshot = await provider.fetch_player(key.scope, key.player, key.kind, key.language)
            fetched_at = monotonic()
            if snapshot.cache_ttl_cap is not None:
                ttl = min(ttl, snapshot.cache_ttl_cap)
            identity = snapshot.identity
            result = snapshot.result
            model = result.stats if isinstance(result, BF1Aggregate) else result
            if (
                identity.scope != key.scope
                or positive_id(identity.persona_id) is None
                or (isinstance(key.player, int) and identity.persona_id != key.player)
                or (model.platform, model.persona_id, model.user_id)
                != (key.scope.platform, identity.persona_id, identity.user_id)
            ):
                raise GameToolsError(Failure.IDENTITY_MISMATCH)
            _check_account(identity.user_id, expected_user_id)
            if ttl > 0:
                canonical = replace(key, player=identity.persona_id)
                if (previous := self._cached(canonical)) is not None:
                    _check_result_account(previous.result, identity.user_id)
                if isinstance(key.player, str):
                    self._cache_name(key.player, identity, fetched_at + ttl)
                key = canonical
                if key.kind != "all":
                    all_key = replace(key, kind="all")
                    if (previous := self._cached(all_key)) is not None:
                        # A direct snapshot supersedes a projection of the older aggregate.
                        previous.superseded |= {key.kind}
        if ttl > 0:
            cache = self._cache_for(key)
            cache[key] = CachedResult(fetched_at + ttl, result)
            if len(cache) > CACHE_SIZE:
                cache.popitem(last=False)
        return result

    def _cache_name(self, name: str, identity: PlayerIdentity, expires: float) -> None:
        key = (identity.scope, name.casefold())
        names = self._names_for(identity.scope)
        if (previous := names.get(key)) is not None and previous[0] > monotonic():
            known = previous[1]
            if known.persona_id != identity.persona_id:
                raise GameToolsError(Failure.IDENTITY_MISMATCH)
            _check_account(identity.user_id, known.user_id)
            if identity.user_id is None:
                identity = known
        names[key] = (expires, identity)
        names.move_to_end(key)
        if len(names) > CACHE_SIZE:
            names.popitem(last=False)

    async def aclose(self) -> None:
        self._closed = True
        tasks = list(self._in_flight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._cache.clear()
        self._names.clear()
        self._shadow_cache.clear()
        self._shadow_names.clear()
        try:
            await self.client.aclose()
        finally:
            if self._shadow_provider is not None:
                await self._shadow_provider.aclose()
