import asyncio
import re
import sqlite3
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from time import monotonic, time
from typing import Any, Generic, TypeVar, cast

from nonebot import logger

from .bf1_aggregate import BF1Aggregate, DetailSection, SectionState
from .bf1_bf_manager import (
    BF_MANAGER_SOURCE,
    SUPPORTED_VIEWS,
    BFManagerPlayerProvider,
    BFManagerProfile,
)
from .bf1_details import DetailStats, equipment_identity, equipment_matches
from .bf1_gametools import ENDPOINTS, GAMETOOLS_SOURCE, GameToolsPlayerProvider
from .bf1_provider import (
    Player,
    PlayerIdentity,
    PlayerProvider,
    PlayerQueryKind,
    PlayerResult,
    PlayerScope,
    QueryKind,
    QueryResult,
)
from .bf1_servers import (
    SERVER_ENDPOINTS,
    ServerDetails,
    ServerKind,
    ServerQuery,
    ServerRequest,
    ServerResult,
    ServerResults,
    parse_server_result,
    server_request,
)
from .bf1_stats import BF1Stats as BF1Stats
from .bf1_stats import parse_stats as parse_stats
from .bf1_values import MAX_INT64, positive_id
from .bf1_vehicles import summarize_vehicles
from .bf_manager import BFManagerClient
from .bindings import BindingService, validate_eaid
from .config import Config
from .database import BindingState, UserKey, VerifiedBinding
from .gametools import Failure, FailureCause, GameToolsClient, GameToolsError
from .names import HAN

CACHE_SIZE = 256
MAX_IN_FLIGHT = 8
PERSONA_ID = re.compile(r"[1-9][0-9]{0,18}")
RECOVERABLE = frozenset(
    {
        Failure.NOT_FOUND,
        Failure.NAME_UNVERIFIED,
        Failure.UNSUPPORTED,
        Failure.INVALID_DATA,
        Failure.TIMEOUT,
        Failure.API_UNAVAILABLE,
        Failure.RATE_LIMITED,
        Failure.UNAUTHORIZED,
        Failure.FORBIDDEN,
        Failure.INCOMPLETE_CATEGORY,
    }
)


class NoBinding(LookupError):
    pass


class InvalidPersonaID(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ServerLookup:
    game: str
    kind: ServerKind
    params: tuple[tuple[str, str], ...]
    source: str = GAMETOOLS_SOURCE
    view: str | None = None


@dataclass(frozen=True, slots=True)
class PlayerLookup:
    scope: PlayerScope
    kind: PlayerQueryKind
    player: Player
    language: str


@dataclass(frozen=True, slots=True)
class RoutedLookup:
    player: Player
    kind: PlayerQueryKind
    platform: str
    language: str
    reuse_aggregate: bool
    equipment_name: str | None
    by_category: bool
    expected_pid: int | None


@dataclass(frozen=True, slots=True)
class RoutedResult:
    result: PlayerResult
    proof: BFManagerProfile | None = None


SharedResult = TypeVar("SharedResult")
RouteKey = RoutedLookup | ServerLookup
RouteResult = RoutedResult | ServerResult


@dataclass(slots=True)
class SharedRequest(Generic[SharedResult]):
    task: asyncio.Task[SharedResult]
    waiters: int = 0


Lookup = PlayerLookup | ServerLookup
Result = QueryResult | BF1Aggregate | ServerResult


@dataclass(slots=True)
class CachedResult:
    expires_at: float
    result: Result
    superseded: frozenset[QueryKind] = frozenset()


@dataclass(frozen=True, slots=True)
class CachedProfile:
    expires_at: float
    user_id: int | None
    name: str | None
    avatar_url: str | None


@dataclass(frozen=True, slots=True)
class CachedName:
    expires_at: float
    identity: PlayerIdentity
    proof: BFManagerProfile | None = None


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


async def _gather_modules(*modules: Coroutine[Any, Any, Any]) -> list[Any]:
    # Recoverable failures are handled inside the modules. A terminal failure
    # (e.g. conflicting PID) must also release the remaining route waiters.
    tasks = [asyncio.create_task(module) for module in modules]
    try:
        return await asyncio.gather(*tasks)
    finally:
        unfinished = [task for task in tasks if not task.done()]
        for task in unfinished:
            if not task.cancelling():
                task.cancel()
        if unfinished:
            await asyncio.gather(*unfinished, return_exceptions=True)


def _ranking(detail: DetailStats | None) -> DetailSection:
    if detail is None:
        return DetailSection(SectionState.MISSING)
    state = SectionState.AVAILABLE if detail.entries else SectionState.EMPTY
    return DetailSection(SectionState.PARTIAL if detail.skipped_rows else state, detail)


class BF1Service:
    def __init__(
        self,
        client: GameToolsClient,
        bindings: BindingService | None,
        config: Config,
        *,
        player_provider: PlayerProvider | None = None,
        shadow_provider: BFManagerPlayerProvider | None = None,
        bf_manager_provider: BFManagerPlayerProvider | None = None,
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
                    or bf_manager_provider
                    or BFManagerPlayerProvider(BFManagerClient(config))
                )
            except ValueError:
                logger.warning("[Battlefield] bf-manager 配置无效，使用 GameTools")
        self._dual_source = self._shadow_provider is not None and shadow_provider is None
        self._order = (config.battlefield_primary_provider, GAMETOOLS_SOURCE)
        if config.battlefield_primary_provider == GAMETOOLS_SOURCE:
            self._order = (GAMETOOLS_SOURCE, BF_MANAGER_SOURCE)
        if not self._dual_source:
            self._order = (self._player_provider.source,)
        if self._dual_source and config.battlefield_default_platform == "pc":
            logger.info("[Battlefield] PC 战绩主源 {}，备用 {}", *self._order)
        else:
            logger.info("[Battlefield] 玩家查询来源 GameTools")
        self.bindings = bindings
        self.platform = config.battlefield_default_platform
        self.language = config.battlefield_default_language
        self.ttl = config.battlefield_cache_ttl
        self.server_ttl = config.battlefield_server_cache_ttl
        self.status_ttl = config.battlefield_status_cache_ttl
        self._shadow_ttl = config.battlefield_bf_manager_cache_ttl
        self._persist_bindings = config.battlefield_bf_manager_persist_bindings
        self._identity_ttls = {
            GAMETOOLS_SOURCE: config.battlefield_identity_cache_ttl,
            BF_MANAGER_SOURCE: config.battlefield_bf_manager_identity_cache_ttl,
        }
        self._profile_ttls = {
            GAMETOOLS_SOURCE: config.battlefield_profile_cache_ttl,
            BF_MANAGER_SOURCE: config.battlefield_bf_manager_profile_cache_ttl,
        }
        self._cache: OrderedDict[Lookup, CachedResult] = OrderedDict()
        self._names: OrderedDict[tuple[PlayerScope, str], CachedName] = OrderedDict()
        self._shadow_cache: OrderedDict[Lookup, CachedResult] = OrderedDict()
        self._shadow_names: OrderedDict[tuple[PlayerScope, str], CachedName] = OrderedDict()
        self._profiles: dict[str, OrderedDict[tuple[PlayerScope, int], CachedProfile]] = {
            GAMETOOLS_SOURCE: OrderedDict(),
            BF_MANAGER_SOURCE: OrderedDict(),
        }
        self._in_flight: dict[Lookup, asyncio.Task[Result]] = {}
        self._fetch_waiters: dict[asyncio.Task[Result], int] = {}
        self._routing: dict[RouteKey, SharedRequest[RouteResult]] = {}
        self._identity_flights: dict[tuple[PlayerScope, str], SharedRequest[BFManagerProfile]] = {}
        self._closed = False

    async def stats_for(self, user: UserKey | None, eaid: Player | None = None) -> BF1Stats:
        return cast(BF1Stats, await self.query_for(user, "stats", eaid))

    async def get_stats(self, player: Player) -> BF1Stats:
        return await self.stats_for(None, player)

    @property
    def uses_provider_routing(self) -> bool:
        return self._dual_source

    @property
    def uses_verified_bindings(self) -> bool:
        return self._dual_source and self._persist_bindings and self.platform == "pc"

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
        equipment_name: str | None = None,
        by_category: bool = False,
    ) -> QueryResult:
        if self._dual_source:
            return cast(
                QueryResult,
                await self._routed(
                    kind,
                    user,
                    player,
                    reuse_aggregate=reuse_aggregate,
                    equipment_name=equipment_name,
                    by_category=by_category,
                ),
            )
        key, binding, expected_user_id = await self._player_lookup(kind, user, player)
        result = cast(
            QueryResult,
            await self._query(
                key, reuse_aggregate=reuse_aggregate, expected_user_id=expected_user_id
            ),
        )
        await self._remember_binding(binding, result.persona_id, key.scope)
        if result.persona_id is not None and self._profile_ttls.get(key.scope.source) is not None:
            return self._display_profile(key.scope, result, result.persona_id, None)
        return result

    async def aggregate_for(
        self, user: UserKey | None, player: Player | None = None
    ) -> BF1Aggregate:
        if self._dual_source:
            return cast(BF1Aggregate, await self._routed("all", user, player))
        key, binding, expected_user_id = await self._player_lookup("all", user, player)
        result = cast(BF1Aggregate, await self._query(key, expected_user_id=expected_user_id))
        await self._remember_binding(binding, result.stats.persona_id, key.scope)
        return result

    async def equipment_by_name(self, result: DetailStats, name: str) -> tuple[DetailStats, str]:
        if (
            self._dual_source
            or result.kind not in ("weapons", "vehicles")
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
        if self._dual_source:
            return await self.aggregate_for(user, player)
        all_key, binding, expected_user_id = await self._player_lookup("all", user, player)
        if (
            all_key.scope.source == GAMETOOLS_SOURCE
            and isinstance(all_key.player, int)
            and any(self._cached(replace(all_key, kind=k)) for k in ("weapons", "vehicles"))
        ):
            # Reuse the same partial-failure and concurrency policy on a warm GT-only query.
            result = await self._routed("all", None, all_key.player)
            _check_result_account(result, expected_user_id)
            await self._remember_binding(binding, result.stats.persona_id, all_key.scope)
            return result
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
        return await self._fill_rankings(result)

    async def _fill_rankings(self, base: BF1Aggregate) -> BF1Aggregate:
        """GameTools-only mode. Never refetch complete or explicitly empty sections."""
        pid = base.stats.persona_id
        if pid is None:
            return base

        async def section(kind):
            current = base.section(kind)
            if current.data is not None:
                return current
            try:
                result = await self.query_for(None, kind, pid, reuse_aggregate=True)
                _check_account(result.user_id, base.stats.user_id)
            except GameToolsError as exc:
                if exc.reason not in RECOVERABLE and exc.reason != Failure.BUSY:
                    raise
                return current
            return _ranking(result)

        weapons, vehicles = await _gather_modules(section("weapons"), section("vehicles"))
        return replace(base, weapons=weapons, vehicles=vehicles)

    def _supports(self, scope: PlayerScope, kind: PlayerQueryKind) -> bool:
        if scope.source == BF_MANAGER_SOURCE:
            return self._shadow_provider is not None and self._shadow_provider.supports(scope, kind)
        return kind in ENDPOINTS

    async def _routed(
        self,
        kind: PlayerQueryKind,
        user: UserKey | None,
        player: Player | None,
        *,
        reuse_aggregate: bool = False,
        equipment_name: str | None = None,
        by_category: bool = False,
    ) -> PlayerResult:
        state = None
        anchor = None
        expected_pid = None
        if player is None and user is not None and self.uses_verified_bindings:
            if self.bindings is None:
                raise sqlite3.OperationalError("Battlefield bindings unavailable")
            state = await self.bindings.lookup_verified(user)
            if state is None:
                raise NoBinding
            anchor = state.verified
            if anchor is not None:
                expected_pid = anchor.persona_id
                if state.legacy_pid not in (None, expected_pid):
                    raise GameToolsError(Failure.IDENTITY_MISMATCH)
                if anchor.expires_at is not None and anchor.expires_at <= time():
                    anchor = None
            player = parse_player(state.legacy_pid or (anchor.persona_id if anchor else state.eaid))
            binding = None
        else:
            player, binding = await self._selector(user, player)
        if self._closed:
            raise GameToolsError(Failure.API_UNAVAILABLE)
        key = RoutedLookup(
            player,
            kind,
            self.platform,
            self.language,
            reuse_aggregate,
            equipment_name,
            by_category,
            expected_pid,
        )
        run = self._dashboard if kind == "all" else self._route
        routed = cast(RoutedResult, await self._join_route(key, partial(run, key)))
        result = routed.result
        model = result.stats if isinstance(result, BF1Aggregate) else result
        if model.source == "GameTools":
            if (
                state is not None
                and user is not None
                and state.verified is None
                and state.legacy_pid is None
            ):
                await self._remember_binding(
                    (user, state.eaid),
                    model.persona_id,
                    PlayerScope("bf1", key.platform, GAMETOOLS_SOURCE),
                    revision=state.revision,
                )
            await self._remember_binding(
                binding, model.persona_id, PlayerScope("bf1", key.platform, GAMETOOLS_SOURCE)
            )
        elif state is not None and user is not None and routed.proof is not None:
            await self._remember_verified(user, state, routed.proof)
        if (
            anchor is not None
            and isinstance(model, (BF1Stats, DetailStats))
            and (
                model.source == anchor.source
                and model.player_name == f"#{anchor.persona_id}"
                and time() - anchor.verified_at < self._profile_ttl(anchor.source)
            )
        ):
            display = replace(model, player_name=anchor.display_name)
            result = replace(result, stats=display) if isinstance(result, BF1Aggregate) else display
        return result

    async def _join_route(
        self, key: RouteKey, run: Callable[[], Coroutine[Any, Any, RouteResult]]
    ) -> RouteResult:
        if self._closed:
            raise GameToolsError(Failure.API_UNAVAILABLE)
        request = self._routing.get(key)
        if request is None or request.task.done():
            request = SharedRequest(asyncio.create_task(run()))
            self._routing[key] = request
            request.task.add_done_callback(partial(self._route_complete, key))
        request.waiters += 1
        try:
            return await asyncio.shield(request.task)
        finally:
            request.waiters -= 1
            if request.waiters == 0 and not request.task.done():
                request.task.cancel()
                if self._routing.get(key) is request:
                    del self._routing[key]

    def _route_complete(self, key: RouteKey, task: asyncio.Task[RouteResult]) -> None:
        if (request := self._routing.get(key)) is not None and request.task is task:
            del self._routing[key]
        if not task.cancelled():
            task.exception()

    async def _route_sources(
        self,
        kind: str,
        platform: str,
        attempt: Callable[[PlayerScope], Awaitable[SharedResult]],
    ) -> tuple[SharedResult, bool]:
        failure: GameToolsError | None = None
        priority = {Failure.UNSUPPORTED: 0, Failure.NOT_FOUND: 1, Failure.NAME_UNVERIFIED: 2}
        for index, source in enumerate(self._order):
            scope = PlayerScope("bf1", platform, source)
            try:
                result = await attempt(scope)
            except GameToolsError as exc:
                retry = exc.reason in RECOVERABLE
                logger.debug(
                    "[Battlefield] event=provider_failed view={} source={} reason={} cause={} fallback={}",
                    kind,
                    source,
                    exc.reason.value,
                    exc.cause.value if exc.cause else exc.reason.value,
                    retry and index + 1 < len(self._order),
                )
                if not retry:
                    raise
                if failure is None or priority.get(exc.reason, 3) > priority.get(failure.reason, 3):
                    failure = exc
                continue
            logger.debug(
                "[Battlefield] event=provider_selected view={} source={} fallback={}",
                kind,
                source,
                index > 0,
            )
            return result, index > 0
        raise failure or GameToolsError(Failure.UNSUPPORTED)

    async def _dashboard(self, route: RoutedLookup) -> RoutedResult:
        """Resolve once, then share PID-scoped requests with standalone commands."""
        scope = PlayerScope("bf1", route.platform, self._order[0])
        key, expected = self._scoped_lookup(scope, "all", route.player, route.language)
        pid = key.player
        proof = None
        base = None
        career_failure = None
        if scope.source == BF_MANAGER_SOURCE and self._supports(scope, "all"):
            if isinstance(pid, str):
                try:
                    proof = await self._resolve_bf_manager(scope, pid)
                except GameToolsError as exc:
                    if exc.reason not in RECOVERABLE:
                        raise
                    # Only the fallback name index can provide a verified PID now.
                    logger.debug(
                        "[Battlefield] event=provider_failed view=identity source=bf-manager reason={} fallback=True",
                        exc.reason.value,
                    )
                    gt = PlayerScope("bf1", route.platform, GAMETOOLS_SOURCE)
                    lookup, account = self._scoped_lookup(gt, "all", pid, route.language)
                    try:
                        data = cast(
                            BF1Aggregate, await self._query(lookup, expected_user_id=account)
                        )
                    except GameToolsError as fallback:
                        if fallback.reason in (
                            Failure.NOT_FOUND,
                            Failure.NAME_UNVERIFIED,
                        ) and exc.reason not in (Failure.NOT_FOUND, Failure.NAME_UNVERIFIED):
                            raise exc from fallback
                        raise
                    base = replace(data, stats=replace(data.stats, used_backup=True))
                    pid = data.stats.persona_id
                else:
                    pid = proof.identity.persona_id
            elif isinstance(route.player, str):
                known = self._cached_name(scope, route.player)
                proof = known.proof if known else None
        elif isinstance(pid, str) or not any(
            self._cached(replace(key, kind=k)) or replace(key, kind=k) in self._in_flight
            for k in ("stats", "weapons", "vehicles")
        ):
            # Cold GameTools /all can satisfy every module in a single response.
            try:
                fetched = await self._route(route)
            except GameToolsError as exc:
                if isinstance(pid, str) or exc.reason not in RECOVERABLE:
                    raise
                # Both career sources failed. Keep independently usable rankings.
                career_failure = exc
            else:
                base = cast(BF1Aggregate, fetched.result)
                proof = fetched.proof
                pid = base.stats.persona_id
        if not isinstance(pid, int) or route.expected_pid not in (None, pid):
            raise GameToolsError(Failure.IDENTITY_MISMATCH)

        async def module(kind: QueryKind):
            if kind == "stats" and career_failure:
                return career_failure
            if base is not None and kind == "stats":
                return base.stats
            existing = base.section(kind).data if base else None
            if existing is not None and not base.stats.used_backup:
                return existing
            request = replace(route, kind=kind, player=pid, expected_pid=None, reuse_aggregate=True)
            try:
                if existing is not None:
                    # Even a no-store backup /all is reusable within this request.
                    result = (await self._route(request, backup=existing)).result
                else:
                    result = (await self._join_route(request, partial(self._route, request))).result
                _check_result_account(result, expected)
                return result
            except GameToolsError as exc:
                if exc.reason not in RECOVERABLE and exc.reason != Failure.BUSY:
                    raise
                return exc

        career, weapons, vehicles = await _gather_modules(
            module("stats"), module("weapons"), module("vehicles")
        )
        details = [item for item in (weapons, vehicles) if isinstance(item, DetailStats)]
        if isinstance(career, GameToolsError):
            if not details:
                raise career
            row = details[0]
            stats = BF1Stats(
                player_name=row.player_name,
                rank=None,
                seconds_played=None,
                kills=None,
                deaths=None,
                kd=None,
                kpm=None,
                spm=None,
                win_percent=None,
                persona_id=pid,
                platform=route.platform,
                avatar_url=row.avatar_url,
                queried_at=row.queried_at,
                source=row.source,
                used_backup=row.used_backup,
            )
        else:
            stats = career
        accounts = {item.user_id for item in (stats, *details) if item.user_id is not None}
        if len(accounts) > 1:
            raise GameToolsError(Failure.IDENTITY_MISMATCH)
        if proof:
            stats = replace(
                stats,
                player_name=proof.name or stats.player_name,
                avatar_url=stats.avatar_url
                or (proof.avatar_url if stats.source == BF_MANAGER_SOURCE else None),
            )
        logger.debug(
            "[Battlefield] event=dashboard pid={} career={} weapons={} vehicles={}",
            pid,
            stats.source if not isinstance(career, GameToolsError) else "missing",
            getattr(weapons, "source", "missing"),
            getattr(vehicles, "source", "missing"),
        )
        missing = DetailSection(SectionState.MISSING)
        return RoutedResult(
            BF1Aggregate(
                stats,
                _ranking(weapons if isinstance(weapons, DetailStats) else None),
                _ranking(vehicles if isinstance(vehicles, DetailStats) else None),
                base.classes if base else missing,
                base.modes if base else missing,
                career_available=not isinstance(career, GameToolsError),
            ),
            proof,
        )

    async def _route(
        self, route: RoutedLookup, *, backup: DetailStats | None = None
    ) -> RoutedResult:
        selector = route.player
        verified_profile: BFManagerProfile | None = None

        async def attempt(scope: PlayerScope) -> RoutedResult:
            nonlocal selector, verified_profile
            if backup is not None and scope.source != self._order[0]:
                return RoutedResult(backup)
            if not self._supports(scope, route.kind):
                raise GameToolsError(Failure.UNSUPPORTED)
            is_gametools = scope.source == GAMETOOLS_SOURCE
            language = route.language
            if is_gametools and route.equipment_name and not HAN.search(route.equipment_name):
                # Request the English listing directly for exact English input, without a requery.
                language = "en-us"
            key, expected = self._scoped_lookup(scope, route.kind, route.player, language)
            if isinstance(selector, int):
                if isinstance(key.player, int) and key.player != selector:
                    raise GameToolsError(Failure.IDENTITY_MISMATCH)
                key = replace(key, player=selector)
            fresh_profile = None
            proof = None
            try:
                if not is_gametools:
                    if isinstance(key.player, str):
                        fresh_profile = await self._resolve_bf_manager(scope, key.player)
                        verified_profile = fresh_profile
                        proof = fresh_profile
                        selector = fresh_profile.identity.persona_id
                        key = replace(key, player=selector)
                    elif isinstance(route.player, str):
                        known = self._cached_name(scope, route.player)
                        proof = known.proof if known is not None else None
                if isinstance(key.player, int) and route.expected_pid not in (None, key.player):
                    raise GameToolsError(Failure.IDENTITY_MISMATCH)
                result = cast(
                    PlayerResult,
                    await self._query(
                        key,
                        reuse_aggregate=route.reuse_aggregate
                        or (not is_gametools and route.kind in ("stats", "classes", "modes")),
                        expected_user_id=expected,
                    ),
                )
            except GameToolsError:
                if isinstance(key.player, int):
                    selector = key.player
                raise
            model = result.stats if isinstance(result, BF1Aggregate) else result
            raw_model = model
            if model.persona_id is not None:
                if route.expected_pid not in (None, model.persona_id):
                    raise GameToolsError(Failure.IDENTITY_MISMATCH)
                selector = model.persona_id
                if (
                    is_gametools
                    and verified_profile
                    and verified_profile.identity.persona_id == selector
                ):
                    # A previously verified current name belongs to the shared PID. Stats and avatar stay source-scoped.
                    fresh_profile = replace(verified_profile, avatar_url=None)
                display = self._display_profile(scope, model, selector, fresh_profile)
                if display is not model:
                    result = (
                        replace(result, stats=display)
                        if isinstance(result, BF1Aggregate)
                        else display
                    )
                    model = display
            if route.by_category and isinstance(model, DetailStats) and model.entries:
                summary = summarize_vehicles(model)
                if summary is None:
                    raise GameToolsError(Failure.INCOMPLETE_CATEGORY)
                result = summary
            self._log_player_result(scope, route.kind, raw_model)
            return RoutedResult(result, proof)

        routed, used_backup = await self._route_sources(route.kind, route.platform, attempt)
        if not used_backup:
            return routed
        result = routed.result
        marked = (
            replace(result, stats=replace(result.stats, used_backup=True))
            if isinstance(result, BF1Aggregate)
            else replace(result, used_backup=True)
        )
        return replace(routed, result=marked)

    @staticmethod
    def _log_player_result(scope: PlayerScope, kind: str, model: QueryResult) -> None:
        missing = [
            field for field in ("player_name", "avatar_url") if getattr(model, field) is None
        ]
        if isinstance(model, BF1Stats):
            missing.extend(
                field
                for field in ("rank", "seconds_played", "kills", "deaths")
                if getattr(model, field) is None
            )
        else:
            equipment = [entry for entry in model.entries if hasattr(entry, "image_url")]
            images_missing = sum(getattr(entry, "image_url", None) is None for entry in equipment)
            if images_missing:
                missing.append(f"image_url:{images_missing}")
        logger.debug(
            "[Battlefield] event=player_result source={} view={} pid={} outcome={} missing={} invalid_rows={}",
            scope.source,
            kind,
            model.persona_id,
            "empty" if isinstance(model, DetailStats) and not model.entries else "ok",
            ",".join(missing) or "-",
            model.skipped_rows if isinstance(model, DetailStats) else 0,
        )

    def _display_profile(
        self, scope: PlayerScope, model: QueryResult, pid: int, fresh: BFManagerProfile | None
    ) -> QueryResult:
        profile = self._profile(scope, pid)
        name = (
            (fresh.name if fresh else None)
            or model.player_name
            or (profile.name if profile else None)
            or f"#{pid}"
        )
        avatar = (
            model.avatar_url
            or (fresh.avatar_url if fresh else None)
            or (profile.avatar_url if profile else None)
        )
        if (name, avatar) == (model.player_name, model.avatar_url):
            return model
        return replace(model, player_name=name, avatar_url=avatar)

    async def _resolve_bf_manager(self, scope: PlayerScope, name: str) -> BFManagerProfile:
        provider = self._shadow_provider
        if self._closed or provider is None:
            raise GameToolsError(Failure.API_UNAVAILABLE)
        key = (scope, name.casefold())
        request = self._identity_flights.get(key)
        while request is not None and request.task.cancelling() and not request.task.done():
            await asyncio.wait((request.task,))
            if self._closed:
                raise GameToolsError(Failure.API_UNAVAILABLE)
            request = self._identity_flights.get(key)
        if request is None or request.task.done():
            if request is not None:
                del self._identity_flights[key]
            if self._in_flight_count() >= MAX_IN_FLIGHT:
                raise GameToolsError(Failure.BUSY)
            request = SharedRequest(
                asyncio.create_task(self._fetch_bf_manager_identity(provider, scope, name))
            )
            self._identity_flights[key] = request
            request.task.add_done_callback(partial(self._complete_identity, key))
        request.waiters += 1
        try:
            return await asyncio.shield(request.task)
        finally:
            request.waiters -= 1
            if request.waiters == 0 and not request.task.done():
                request.task.cancel()

    def _complete_identity(
        self, key: tuple[PlayerScope, str], task: asyncio.Task[BFManagerProfile]
    ) -> None:
        if (request := self._identity_flights.get(key)) is not None and request.task is task:
            del self._identity_flights[key]
        if not task.cancelled():
            task.exception()

    async def _fetch_bf_manager_identity(
        self, provider: BFManagerPlayerProvider, scope: PlayerScope, name: str
    ) -> BFManagerProfile:
        started = monotonic()
        try:
            profile = await provider.resolve_identity(scope, name)
        finally:
            logger.debug(
                "[Battlefield] event=identity_lookup source={} ms={:.1f}",
                scope.source,
                1000 * (monotonic() - started),
            )
        if profile.identity.scope != scope or positive_id(profile.identity.persona_id) is None:
            raise GameToolsError(Failure.IDENTITY_MISMATCH)
        observed = monotonic()
        logger.debug(
            "[Battlefield] event=identity_resolved source={} platform={} pid={} current_name_matches={}",
            scope.source,
            scope.platform,
            profile.identity.persona_id,
            bool(profile.name and profile.name.casefold() == name.casefold()),
        )
        # A reverse lookup can verify a historical result for this request. It cannot renew its alias.
        if profile.name and profile.name.casefold() == name.casefold():
            expires = self._expiry(observed, self._identity_ttl(scope.source), profile.cache_until)
            self._cache_name(name, profile.identity, expires, replace(profile, avatar_url=None))
        self._verify_profile(
            profile.identity,
            profile.name,
            profile.avatar_url,
            self._expiry(observed, self._profile_ttl(scope.source), profile.cache_until),
        )
        return profile

    async def _player_lookup(
        self, kind: PlayerQueryKind, user: UserKey | None, player: Player | None
    ) -> tuple[PlayerLookup, tuple[UserKey, str] | None, int | None]:
        scope = PlayerScope("bf1", self.platform, self._player_provider.source)
        player, binding = await self._selector(user, player)
        key, expected_user_id = self._scoped_lookup(scope, kind, player, self.language)
        return key, binding, expected_user_id

    async def _selector(
        self,
        user: UserKey | None,
        player: Player | None,
    ) -> tuple[Player, tuple[UserKey, str] | None]:
        binding = None
        if player is None:
            if user is None:
                raise NoBinding
            if self.bindings is None:
                raise sqlite3.OperationalError("Battlefield bindings unavailable")
            row = await self.bindings.lookup(user, self.platform)
            if row is None:
                raise NoBinding
            eaid, persona_id = row
            # SQLite v2 anchors belong to the original GameTools identity scope.
            if self._player_provider.source != GAMETOOLS_SOURCE:
                persona_id = None
            player = persona_id if persona_id is not None else eaid
            if persona_id is None and self._player_provider.source == GAMETOOLS_SOURCE:
                binding = (user, eaid)
        return parse_player(player), binding

    def _scoped_lookup(
        self, scope: PlayerScope, kind: PlayerQueryKind, player: Player, language: str
    ) -> tuple[PlayerLookup, int | None]:
        expected_user_id = None
        if isinstance(player, str) and (known := self._cached_name(scope, player)) is not None:
            player = known.identity.persona_id
            expected_user_id = known.identity.user_id
        return PlayerLookup(scope, kind, player, language), expected_user_id

    def _names_for(self, scope: PlayerScope) -> OrderedDict[tuple[PlayerScope, str], CachedName]:
        return self._shadow_names if scope.source == BF_MANAGER_SOURCE else self._names

    def _cached_name(self, scope: PlayerScope, name: str) -> CachedName | None:
        names = self._names_for(scope)
        key = (scope, name.casefold())
        if (record := names.get(key)) is not None:
            if record.expires_at <= monotonic():
                del names[key]
                return None
            names.move_to_end(key)
        return record

    def _identity_ttl(self, source: str) -> float:
        ttl = self._identity_ttls.get(source)
        return ttl if ttl is not None else self._stats_ttl(source)

    def _profile_ttl(self, source: str) -> float:
        ttl = self._profile_ttls.get(source)
        return ttl if ttl is not None else self._stats_ttl(source)

    def _stats_ttl(self, source: str) -> float:
        return self._shadow_ttl if source == BF_MANAGER_SOURCE else self.ttl

    @staticmethod
    def _expiry(observed: float, ttl: float, cap: float | None) -> float:
        expires = observed + ttl
        return min(expires, cap) if cap is not None else expires

    async def _remember_binding(
        self,
        binding: tuple[UserKey, str] | None,
        persona_id: int | None,
        scope: PlayerScope,
        *,
        revision: bytes | None = None,
    ) -> None:
        if binding is not None and persona_id is not None and self.bindings is not None:
            user, eaid = binding
            try:
                if revision is None:
                    await self.bindings.remember(user, eaid, scope.platform, persona_id)
                else:
                    await self.bindings.remember(
                        user, eaid, scope.platform, persona_id, revision=revision
                    )
            except sqlite3.Error as exc:
                logger.warning("[Battlefield] 无法保存已验证的绑定身份（{}）", type(exc).__name__)

    async def _remember_verified(
        self, user: UserKey, state: BindingState, profile: BFManagerProfile
    ) -> None:
        scope = profile.identity.scope
        if (
            self.bindings is None
            or scope != PlayerScope("bf1", "pc", BF_MANAGER_SOURCE)
            or not profile.name
            or profile.name.casefold() != state.eaid.casefold()
        ):
            return
        expires_at = None
        if profile.cache_until is not None:
            remaining = profile.cache_until - monotonic()
            if remaining <= 0:
                return
            expires_at = time() + remaining
        proof = VerifiedBinding(
            profile.identity.persona_id, profile.name, profile.verified_at, expires_at
        )
        try:
            await self.bindings.remember_verified(user, state, proof)
        except sqlite3.Error as exc:
            logger.warning("[Battlefield] 无法保存 bf-manager 绑定证据（{}）", type(exc).__name__)

    async def query_server(self, request: ServerRequest) -> ServerResult:
        kind, params = server_request(request, self.platform, self.language)
        args = tuple(sorted(params.items()))
        if not self._dual_source:
            return cast(ServerResult, await self._query(ServerLookup("bf1", kind, args)))
        view = request.view if isinstance(request, ServerQuery) else None
        key = ServerLookup("bf1", kind, args, view=view)
        return cast(ServerResult, await self._join_route(key, partial(self._route_server, key)))

    async def _route_server(self, key: ServerLookup) -> ServerResult:
        async def attempt(scope: PlayerScope) -> ServerResult:
            result = cast(ServerResult, await self._query(replace(key, source=scope.source)))
            outcome = "empty" if isinstance(result, ServerResults) and not result.servers else "ok"
            logger.debug(
                "[Battlefield] event=server_result source={} view={} outcome={}",
                scope.source,
                key.kind,
                outcome,
            )
            return result

        result, used_backup = await self._route_sources(
            key.kind, dict(key.params)["platform"], attempt
        )
        return replace(result, used_backup=True) if used_backup else result

    def _cache_for(self, key: Lookup) -> OrderedDict[Lookup, CachedResult]:
        source = key.scope.source if isinstance(key, PlayerLookup) else key.source
        if source == BF_MANAGER_SOURCE:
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
        self,
        key: Lookup,
        *,
        reuse_aggregate: bool = False,
        expected_user_id: int | None = None,
    ) -> Result:
        if self._closed:
            raise GameToolsError(Failure.API_UNAVAILABLE)
        if (
            self._dual_source
            and isinstance(key, PlayerLookup)
            and key.scope.source == BF_MANAGER_SOURCE
            and key.kind == "stats"
        ):
            # Both views use exactly the same career endpoint.
            full = await self._query(replace(key, kind="all"), expected_user_id=expected_user_id)
            return cast(BF1Aggregate, full).stats
        source = key.scope.source if isinstance(key, PlayerLookup) else key.source
        cached = self._cached(key)
        if cached is not None:
            logger.debug(
                "[Battlefield] event=query_cache source={} view={} state=hit", source, key.kind
            )
            self._cache_for(key).move_to_end(key)
            return _check_result_account(cached.result, expected_user_id)
        task = self._in_flight.get(key)
        while task is not None and task.cancelling() and not task.done():
            await asyncio.wait((task,))
            if self._closed:
                raise GameToolsError(Failure.API_UNAVAILABLE)
            task = self._in_flight.get(key)
        if task is not None and task.done():
            del self._in_flight[key]
            task = None
        if task is None:
            if reuse_aggregate and isinstance(key, PlayerLookup):
                if (result := self._reuse_aggregate(key)) is not None:
                    logger.debug(
                        "[Battlefield] event=query_cache source={} view={} state=projection",
                        source,
                        key.kind,
                    )
                    return _check_result_account(result, expected_user_id)
            if (
                isinstance(key, PlayerLookup)
                and key.scope.source == BF_MANAGER_SOURCE
                and self._shadow_provider is not None
                and self._shadow_provider.rate_limited
            ):
                raise GameToolsError(Failure.RATE_LIMITED)
            if self._in_flight_count() >= MAX_IN_FLIGHT:
                raise GameToolsError(Failure.BUSY)
            logger.debug(
                "[Battlefield] event=query_cache source={} view={} state=miss", source, key.kind
            )
            task = asyncio.create_task(self._fetch(key, expected_user_id))
            self._in_flight[key] = task
            task.add_done_callback(partial(self._complete, key, monotonic()))
        else:
            logger.debug(
                "[Battlefield] event=query_cache source={} view={} state=joined", source, key.kind
            )
        self._fetch_waiters[task] = self._fetch_waiters.get(task, 0) + 1
        try:
            return _check_result_account(await asyncio.shield(task), expected_user_id)
        finally:
            self._fetch_waiters[task] -= 1
            if not self._fetch_waiters[task]:
                del self._fetch_waiters[task]
                if not task.done() and not task.cancelling():
                    task.cancel()

    def _in_flight_count(self) -> int:
        return len(self._in_flight) + len(self._identity_flights)

    def _complete(self, key: Lookup, started: float, task: asyncio.Task[Result]) -> None:
        source = key.scope.source if isinstance(key, PlayerLookup) else key.source
        logger.debug(
            "[Battlefield] event=query_complete source={} view={} ms={:.1f} outcome={}",
            source,
            key.kind,
            1000 * (monotonic() - started),
            "cancelled" if task.cancelled() else "error" if task.exception() else "ok",
        )
        if self._in_flight.get(key) is task:
            del self._in_flight[key]

    async def _fetch(self, key: Lookup, expected_user_id: int | None) -> Result:
        result: Result
        if isinstance(key, ServerLookup):
            params = dict(key.params)
            ttl = self.status_ttl if key.kind == "status" else self.server_ttl
            if key.source == BF_MANAGER_SOURCE:
                if self._shadow_provider is None:
                    raise GameToolsError(Failure.UNSUPPORTED)
                result, cache_until = await self._shadow_provider.fetch_server(key.kind, params)
                ttl = min(ttl, self._shadow_ttl)
            else:
                path = f"{key.game}/{SERVER_ENDPOINTS[key.kind]}/"
                response = await self.client.get_response(path, params, retry=not self._dual_source)
                result = parse_server_result(key.kind, response.data, params)
                cache_until = response.cache_until
            if isinstance(result, ServerDetails) and key.view and getattr(result, key.view) is None:
                raise GameToolsError(Failure.INVALID_DATA, cause=FailureCause.MISSING)
            if isinstance(result, (ServerResults, ServerDetails)):
                result = replace(result, queried_at=datetime.now(UTC))
            fetched_at = monotonic()
            if cache_until is not None:
                ttl = min(ttl, cache_until - fetched_at)
        else:
            provider = self._player_provider
            ttl = self.ttl
            if key.scope.source == BF_MANAGER_SOURCE:
                if self._shadow_provider is None:
                    raise GameToolsError(Failure.API_UNAVAILABLE)
                provider = self._shadow_provider
                ttl = self._shadow_ttl
            args = (key.scope, key.player, key.kind, key.language)
            if self._dual_source and isinstance(provider, BFManagerPlayerProvider):
                snapshot = await provider.fetch_player(*args, direct_pid=True)
            elif self._dual_source and isinstance(provider, GameToolsPlayerProvider):
                snapshot = await provider.fetch_player(*args, single_request=True)
            else:
                snapshot = await provider.fetch_player(*args)
            fetched_at = monotonic()
            cap = None
            if snapshot.cache_ttl_cap is not None:
                ttl = min(ttl, snapshot.cache_ttl_cap)
                cap = fetched_at + snapshot.cache_ttl_cap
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
            if self._dual_source:
                expected_source = (
                    BF_MANAGER_SOURCE if key.scope.source == BF_MANAGER_SOURCE else "GameTools"
                )
                if model.source != expected_source:
                    raise GameToolsError(Failure.INVALID_DATA)
            canonical = replace(key, player=identity.persona_id)
            if ttl > 0 and (previous := self._cached(canonical)) is not None:
                _check_result_account(previous.result, identity.user_id)
            if key.scope.source in self._profiles and (
                self._dual_source or self._profile_ttls[key.scope.source] is not None
            ):
                self._verify_profile(
                    identity,
                    model.player_name,
                    model.avatar_url,
                    self._expiry(fetched_at, self._profile_ttl(key.scope.source), cap),
                )
            if isinstance(key.player, str):
                expires = self._expiry(fetched_at, self._identity_ttl(key.scope.source), cap)
                self._cache_name(key.player, identity, expires)
            if ttl > 0:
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

    def _profile(self, scope: PlayerScope, pid: int) -> CachedProfile | None:
        profiles = self._profiles[scope.source]
        key = (scope, pid)
        if (profile := profiles.get(key)) is not None:
            if profile.expires_at <= monotonic():
                del profiles[key]
                return None
            profiles.move_to_end(key)
        return profile

    def _verify_profile(
        self, identity: PlayerIdentity, name: str | None, avatar_url: str | None, expires: float
    ) -> None:
        scope, pid = identity.scope, identity.persona_id
        profile = self._profile(scope, pid)
        if profile is not None:
            _check_account(identity.user_id, profile.user_id)
        if (
            expires > monotonic()
            and name is not None
            and (profile is None or not profile.avatar_url or avatar_url or profile.name != name)
        ):
            profiles = self._profiles[scope.source]
            profiles[scope, pid] = CachedProfile(expires, identity.user_id, name, avatar_url)
            profiles.move_to_end((scope, pid))
            if len(profiles) > CACHE_SIZE:
                profiles.popitem(last=False)

    def _cache_name(
        self,
        name: str,
        identity: PlayerIdentity,
        expires: float,
        proof: BFManagerProfile | None = None,
    ) -> None:
        if expires <= monotonic():
            return
        key = (identity.scope, name.casefold())
        names = self._names_for(identity.scope)
        if (previous := self._cached_name(identity.scope, name)) is not None:
            known = previous.identity
            if known.persona_id != identity.persona_id:
                raise GameToolsError(Failure.IDENTITY_MISMATCH)
            _check_account(identity.user_id, known.user_id)
            if identity.user_id is None:
                identity = known
        names[key] = CachedName(expires, identity, proof)
        names.move_to_end(key)
        if len(names) > CACHE_SIZE:
            names.popitem(last=False)

    async def aclose(self) -> None:
        self._closed = True
        tasks = [
            *self._in_flight.values(),
            *(request.task for request in self._routing.values()),
            *(request.task for request in self._identity_flights.values()),
        ]
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._cache.clear()
        self._names.clear()
        self._shadow_cache.clear()
        self._shadow_names.clear()
        for profiles in self._profiles.values():
            profiles.clear()
        try:
            await self.client.aclose()
        finally:
            if self._shadow_provider is not None:
                await self._shadow_provider.aclose()
